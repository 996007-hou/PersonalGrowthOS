"""Local, metadata-only AI budget reservations. No provider, credentials or network IO."""

import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from backend.app.errors import AppError

MAX_MONEY = 2**53 - 1
PURPOSES = {"goal_plan", "record_facts", "recovery_plan"}
# Live stage caps in micros (R1): trial 3 CNY cumulative, monthly 20 CNY, 0.10 CNY per call.
LIVE_TRIAL_CAP_MICROS = 3000000
LIVE_MONTHLY_CAP_MICROS = 20000000
LIVE_PER_CALL_CAP_MICROS = 100000
LIVE_STAGE_KIND = "live_stage"
LIVE_MONTHLY_RECEIPT = {"stage": "monthly", "policy_version": 1}
SCHEMA = """
CREATE TABLE ledger_info (
 id INTEGER PRIMARY KEY CHECK(id=1), ledger_id TEXT NOT NULL,
 format_version INTEGER NOT NULL CHECK(format_version=1)
);
CREATE TABLE settings (
 id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL CHECK(version>=0),
 currency TEXT CHECK(currency IN ('CNY','USD')),
 cycle_limit INTEGER CHECK(cycle_limit>=0), per_call_limit INTEGER CHECK(per_call_limit>=0),
 blocked INTEGER NOT NULL CHECK(blocked IN (0,1)),
 CHECK((currency IS NULL AND cycle_limit IS NULL AND per_call_limit IS NULL) OR
       (currency IS NOT NULL AND cycle_limit IS NOT NULL AND per_call_limit IS NOT NULL
        AND per_call_limit<=cycle_limit))
);
CREATE TABLE commands (
 key TEXT PRIMARY KEY, kind TEXT NOT NULL, request_hash TEXT NOT NULL,
 response_json TEXT, attempt_id TEXT
);
CREATE TABLE attempts (
 attempt_id TEXT PRIMARY KEY, key TEXT NOT NULL UNIQUE, request_digest TEXT NOT NULL,
 purpose TEXT NOT NULL CHECK(purpose IN ('goal_plan','record_facts','recovery_plan')),
 settings_version INTEGER NOT NULL, currency TEXT NOT NULL CHECK(currency IN ('CNY','USD')),
 period TEXT NOT NULL, reserve_micros INTEGER NOT NULL CHECK(reserve_micros>=0),
 actual_micros INTEGER CHECK(actual_micros>=0),
 phase TEXT NOT NULL CHECK(phase IN ('reserved','dispatched','unknown','finished')),
 charge_state TEXT NOT NULL CHECK(charge_state IN ('reserved','settled','unverified')),
 reason_code TEXT, created_at TEXT NOT NULL
);
"""


def _unique_object(pairs):
    """Reject duplicate JSON fields instead of letting the last one win."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate field")
        result[key] = value
    return result


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def conflict(message="本次请求或预算设置已变化，请保留原请求并重新核对。"):
    return AppError("AI_BUDGET_CONFLICT", message, 409)


def money(value, *, nullable=False):
    if nullable and value is None:
        return value
    if type(value) is not int or not 0 <= value <= MAX_MONEY:
        raise AppError("VALIDATION_ERROR", "金额须为有效的非负整数微币值。", 422)
    return value


def command_hash(kind, value):
    return hashlib.sha256(canonical([kind, value]).encode("utf-8")).hexdigest()


def schema_rows(connection):
    return tuple(
        connection.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name"
        ).fetchall()
    )


@lru_cache(maxsize=1)
def trusted_schema():
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.executescript(SCHEMA)
        return schema_rows(connection)


class AiLedger:
    def __init__(self, path: Path, clock=None):
        self.path = Path(path).resolve()
        self.identity_path = self.path.with_suffix(".identity.json")
        self.clock = clock or (lambda: datetime.now(UTC))

    def _now(self):
        value = self.clock()
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise ValueError("AI ledger clock must be timezone-aware")
        return value.astimezone(UTC)

    def _period(self):
        return self._now().astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m")

    def _present(self):
        if self.path.is_symlink() or self.identity_path.is_symlink():
            raise AppError("AI_LEDGER_UNAVAILABLE", "AI用量文件无法核对，在线功能已暂停。", 503)
        database, identity = self.path.exists(), self.identity_path.exists()
        if database != identity:
            raise AppError(
                "AI_LEDGER_UNAVAILABLE", "AI用量文件不完整，不能自动重建或继续发送。", 503
            )
        return database

    def _initialize(self):
        if self._present():
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        identity = {"format": 1, "ledger_id": str(uuid4())}
        # Claim this new store without replacing anything. An interrupted first
        # initialization remains visibly incomplete rather than becoming empty usage.
        with self.identity_path.open("x", encoding="utf-8") as stream:
            stream.write(canonical(identity))
            stream.flush()
            os.fsync(stream.fileno())
        with closing(sqlite3.connect(self.path, isolation_level=None, timeout=5)) as connection:
            connection.execute("PRAGMA synchronous=FULL")
            connection.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
            connection.execute("INSERT INTO ledger_info VALUES (1,?,1)", (identity["ledger_id"],))
            connection.execute("INSERT INTO settings VALUES (1,0,NULL,NULL,NULL,0)")
            connection.commit()

    def _check(self, connection):
        raw = self.identity_path.read_bytes()
        if len(raw) > 1024:
            raise ValueError("Invalid identity")
        identity = json.loads(raw)
        if (
            not isinstance(identity, dict)
            or set(identity) != {"format", "ledger_id"}
            or type(identity["format"]) is not int
            or identity["format"] != 1
            or str(UUID(identity["ledger_id"])) != identity["ledger_id"]
        ):
            raise ValueError("Invalid identity")
        # sqlite3.Row instances do not compare as tuples; compare the complete
        # trusted SQL, including indexes, before accessing stored metadata.
        actual = tuple(tuple(row) for row in schema_rows(connection))
        if (
            actual != trusted_schema()
            or connection.execute("PRAGMA quick_check").fetchall()[0][0] != "ok"
        ):
            raise ValueError("Invalid ledger structure")
        info = connection.execute(
            "SELECT ledger_id,format_version FROM ledger_info WHERE id=1"
        ).fetchone()
        if not info or tuple(info) != (identity["ledger_id"], 1):
            raise ValueError("Ledger identity differs")
        if connection.execute("SELECT COUNT(*) FROM settings").fetchone()[0] != 1:
            raise ValueError("Missing settings")

    @contextmanager
    def _transaction(self, *, write=False, initialize=False):
        connection = None
        try:
            if initialize:
                self._initialize()
            if not self._present():
                raise AppError("AI_LEDGER_UNAVAILABLE", "AI用量账本尚未初始化。", 503)
            connection = sqlite3.connect(
                self.path.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=5
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            self._check(connection)
            yield connection
            if write:
                connection.commit()
        except (sqlite3.Error, OSError, ValueError, TypeError, KeyError) as error:
            raise AppError(
                "AI_LEDGER_UNAVAILABLE",
                "AI用量文件暂时无法核对，输入已保留，请勿重建空账本。",
                503,
            ) from error
        finally:
            if connection is not None:
                connection.rollback()
                connection.close()

    def _snapshot(self, connection=None):
        period = self._period()
        if connection is None:
            return {
                "settings_version": 0,
                "currency": None,
                "cycle_limit_micros": None,
                "per_call_limit_micros": None,
                "period": period,
                "settled_micros": 0,
                "reserved_micros": 0,
                "available_micros": None,
                "unverified_count": 0,
                "blocked": False,
            }
        settings = connection.execute("SELECT * FROM settings WHERE id=1").fetchone()
        settled = connection.execute(
            "SELECT COALESCE(SUM(actual_micros),0) FROM attempts "
            "WHERE period=? AND charge_state='settled'",
            (period,),
        ).fetchone()[0]
        held, uncertain = connection.execute(
            "SELECT COALESCE(SUM(reserve_micros),0),"
            "COALESCE(SUM(charge_state='unverified'),0) FROM attempts "
            "WHERE charge_state IN ('reserved','unverified')"
        ).fetchone()
        limit = settings["cycle_limit"]
        return {
            "settings_version": settings["version"],
            "currency": settings["currency"],
            "cycle_limit_micros": limit,
            "per_call_limit_micros": settings["per_call_limit"],
            "period": period,
            "settled_micros": settled,
            "reserved_micros": held,
            "available_micros": None if limit is None else max(0, limit - settled - held),
            "unverified_count": uncertain,
            "blocked": bool(settings["blocked"]),
        }

    def snapshot(self):
        try:
            if not self._present():
                return self._snapshot()
        except OSError as error:
            raise AppError(
                "AI_LEDGER_UNAVAILABLE", "AI用量文件无法读取，在线功能已暂停。", 503
            ) from error
        with self._transaction() as connection:
            return self._snapshot(connection)

    # --- live stage (H05) ---------------------------------------------------

    def _live_stage(self, connection) -> tuple[str, int]:
        """Read the single no-secret stage receipt; anything unexpected pauses live operations."""
        rows = connection.execute(
            "SELECT response_json FROM commands WHERE kind=?", (LIVE_STAGE_KIND,)
        ).fetchall()
        if not rows:
            return "trial", 0
        if len(rows) != 1:
            raise AppError("AI_LEDGER_UNAVAILABLE", "在线阶段记录异常，已暂停在线功能。", 503)
        try:
            receipt = json.loads(
                rows[0]["response_json"] or "",
                object_pairs_hook=_unique_object,
                parse_constant=lambda constant: (_ for _ in ()).throw(ValueError(constant)),
            )
        except (TypeError, ValueError):
            raise AppError(
                "AI_LEDGER_UNAVAILABLE", "在线阶段记录异常，已暂停在线功能。", 503
            ) from None
        # Python's True == 1 and 1.0 == 1 must not authenticate a stage receipt.
        if (
            not isinstance(receipt, dict)
            or set(receipt) != {"stage", "policy_version"}
            or receipt["stage"] != "monthly"
            or type(receipt["policy_version"]) is not int
            or receipt["policy_version"] != 1
        ):
            raise AppError("AI_LEDGER_UNAVAILABLE", "在线阶段记录异常，已暂停在线功能。", 503)
        return "monthly", 1

    def live_snapshot(self) -> dict:
        """Read-only stage view.

        An absent ledger reports the trial initial state and writes nothing.
        """
        if not self._present():
            return {
                "stage": "trial",
                "policy_version": 0,
                "cumulative_settled_micros": 0,
                "pending_micros": 0,
                "stage_available_micros": LIVE_TRIAL_CAP_MICROS,
                "trial_cap_micros": LIVE_TRIAL_CAP_MICROS,
                "monthly_cap_micros": LIVE_MONTHLY_CAP_MICROS,
                "per_call_cap_micros": LIVE_PER_CALL_CAP_MICROS,
            }
        with self._transaction() as connection:
            return self._live_view(connection)

    def _live_view(self, connection) -> dict:
        stage, policy = self._live_stage(connection)
        period = self._period()
        settled_scope, settled_params = (
            ("", ()) if stage == "trial" else (" AND period=?", (period,))
        )
        settled = connection.execute(
            "SELECT COALESCE(SUM(actual_micros),0) FROM attempts "
            "WHERE currency='CNY' AND charge_state='settled'" + settled_scope,
            settled_params,
        ).fetchone()[0]
        # An unresolved hold from an earlier month can still turn into a charge, so it is never
        # dropped from the stage view: only settled money follows the natural-month boundary.
        pending = connection.execute(
            "SELECT COALESCE(SUM(reserve_micros),0) FROM attempts "
            "WHERE currency='CNY' AND charge_state IN ('reserved','unverified')"
        ).fetchone()[0]
        cap = LIVE_TRIAL_CAP_MICROS if stage == "trial" else LIVE_MONTHLY_CAP_MICROS
        return {
            "stage": stage,
            "policy_version": policy,
            "cumulative_settled_micros": settled,
            "pending_micros": pending,
            "stage_available_micros": max(0, cap - settled - pending),
            "trial_cap_micros": LIVE_TRIAL_CAP_MICROS,
            "monthly_cap_micros": LIVE_MONTHLY_CAP_MICROS,
            "per_call_cap_micros": LIVE_PER_CALL_CAP_MICROS,
        }

    def transition_live_stage(self, key, expected_settings_version, expected_policy_version):
        """One explicit trial -> monthly transition, stored as a no-secret command receipt."""
        self._key(key)
        money(expected_settings_version)
        money(expected_policy_version)
        body = [expected_settings_version, expected_policy_version]
        digest = command_hash(LIVE_STAGE_KIND, body)
        with self._transaction(write=True) as connection:
            previous = self._replay(connection, key, LIVE_STAGE_KIND, digest)
            if previous:
                # The same command replayed: readable state, no second increment.
                return self._live_view(connection)
            stage, policy = self._live_stage(connection)
            before = self._snapshot(connection)
            if (
                stage != "trial"
                or policy != 0
                or expected_policy_version != 0
                or expected_settings_version != before["settings_version"]
            ):
                raise conflict("在线阶段已切换或设置已变化，请刷新后重新核对。")
            if before["blocked"]:
                raise AppError(
                    "AI_BUDGET_EXHAUSTED", "当前预算已暂停，暂不能切换在线阶段。", 409
                )
            connection.execute("UPDATE settings SET version=version+1 WHERE id=1")
            connection.execute(
                "INSERT INTO commands VALUES (?,?,?,?,NULL)",
                (key, LIVE_STAGE_KIND, digest, canonical(LIVE_MONTHLY_RECEIPT)),
            )
            return self._live_view(connection)

    @staticmethod
    def _key(key):
        if not isinstance(key, str) or not 8 <= len(key) <= 128:
            raise AppError("VALIDATION_ERROR", "请保留同一次操作的有效请求标识。", 422)

    @staticmethod
    def _replay(connection, key, kind, digest):
        previous = connection.execute("SELECT * FROM commands WHERE key=?", (key,)).fetchone()
        if previous and (previous["kind"] != kind or previous["request_hash"] != digest):
            raise AppError("AI_IDEMPOTENCY_CONFLICT", "同一请求标识不能用于不同的AI操作。", 409)
        return previous

    def save_budget(
        self, key, expected_version, currency, cycle_limit_micros, per_call_limit_micros
    ):
        self._key(key)
        money(expected_version)
        cycle, per_call = (
            money(cycle_limit_micros, nullable=True),
            money(per_call_limit_micros, nullable=True),
        )
        if not (currency is None and cycle is None and per_call is None):
            if (
                currency not in ("CNY", "USD")
                or cycle is None
                or per_call is None
                or per_call > cycle
            ):
                raise AppError(
                    "VALIDATION_ERROR", "请明确预算币种和两项额度，单次上限不能超过周期上限。", 422
                )
        body = [expected_version, currency, cycle, per_call]
        digest = command_hash("budget", body)
        if expected_version and not self._present():
            raise AppError(
                "AI_LEDGER_UNAVAILABLE", "原AI用量账本已不可用，不能创建空账本代替。", 503
            )
        with self._transaction(write=True, initialize=True) as connection:
            previous = self._replay(connection, key, "budget", digest)
            if previous:
                return json.loads(previous["response_json"])
            before = self._snapshot(connection)
            if expected_version != before["settings_version"] or expected_version == MAX_MONEY:
                raise conflict()
            used = before["settled_micros"] + before["reserved_micros"]
            has_attempts = connection.execute("SELECT EXISTS(SELECT 1 FROM attempts)").fetchone()[0]
            if currency != before["currency"] and has_attempts:
                raise conflict("已有AI调用记录，不能通过修改币种清空或换算用量。")
            if (cycle is None and used) or (cycle is not None and cycle < used):
                raise conflict("新周期额度不能低于已用与尚未查明的预留金额。")
            connection.execute(
                "UPDATE settings SET version=version+1,currency=?,cycle_limit=?,"
                "per_call_limit=? WHERE id=1",
                (currency, cycle, per_call),
            )
            result = self._snapshot(connection)
            connection.execute(
                "INSERT INTO commands VALUES (?, 'budget', ?, ?, NULL)",
                (key, digest, canonical(result)),
            )
            return result

    def _live_reserve_check(self, connection, reserve_micros, currency) -> None:
        """Live-only admission inside the same write transaction as the ordinary budget checks."""
        stage, _policy = self._live_stage(connection)
        if currency != "CNY":
            raise AppError(
                "AI_BUDGET_EXHAUSTED", "在线调用仅支持人民币预算，本次没有派出。", 409
            )
        if reserve_micros > LIVE_PER_CALL_CAP_MICROS:
            raise AppError(
                "AI_BUDGET_EXHAUSTED", "单次预留在0.10元上限之外，本次没有派出。", 409
            )
        mixed = connection.execute(
            "SELECT EXISTS(SELECT 1 FROM attempts WHERE currency<>'CNY')"
        ).fetchone()[0]
        if mixed:
            raise AppError(
                "AI_BUDGET_EXHAUSTED", "存在非人民币历史用量，需先核对后才能在线调用。", 409
            )
        saved = self._snapshot(connection)
        if (
            saved["cycle_limit_micros"] is None
            or saved["cycle_limit_micros"] > LIVE_MONTHLY_CAP_MICROS
        ):
            raise AppError(
                "AI_BUDGET_EXHAUSTED", "月预算超过20元上限，本次没有派出。", 409
            )
        period = self._period()
        settled_scope, settled_params = (
            ("", ()) if stage == "trial" else (" AND period=?", (period,))
        )
        settled = connection.execute(
            "SELECT COALESCE(SUM(actual_micros),0) FROM attempts "
            "WHERE currency='CNY' AND charge_state='settled'" + settled_scope,
            settled_params,
        ).fetchone()[0]
        # An unresolved hold from an earlier month can still turn into a charge, so it is never
        # dropped from the stage view: only settled money follows the natural-month boundary.
        pending = connection.execute(
            "SELECT COALESCE(SUM(reserve_micros),0) FROM attempts "
            "WHERE currency='CNY' AND charge_state IN ('reserved','unverified')"
        ).fetchone()[0]
        cap = LIVE_TRIAL_CAP_MICROS if stage == "trial" else LIVE_MONTHLY_CAP_MICROS
        if settled + pending + reserve_micros > cap:
            label = "试用累计3元上限" if stage == "trial" else "本月20元上限"
            raise AppError(
                "AI_BUDGET_EXHAUSTED", f"{label}已达上限，本次没有派出。", 409
            )

    @staticmethod
    def _attempt(connection, attempt_id):
        row = connection.execute(
            "SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)
        ).fetchone()
        return dict(row) if row else None

    def attempt(self, attempt_id):
        if not self._present():
            return None
        with self._transaction() as connection:
            return self._attempt(connection, str(attempt_id))

    def reserve(
        self, attempt_id, key, request_digest, reserve_micros, currency, expected_version, purpose,
        *, live=False,
    ):
        self._key(key)
        try:
            if not isinstance(attempt_id, str) or str(UUID(attempt_id)) != attempt_id:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise AppError("VALIDATION_ERROR", "AI请求标识无效。", 422) from None
        money(reserve_micros)
        money(expected_version)
        if (
            not isinstance(request_digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", request_digest)
            or currency not in ("CNY", "USD")
            or not isinstance(purpose, str)
            or purpose not in PURPOSES
        ):
            raise AppError("VALIDATION_ERROR", "AI调用的范围或费用依据无效。", 422)
        values = [attempt_id, request_digest, reserve_micros, currency, expected_version, purpose]
        digest = command_hash("reserve", values)
        with self._transaction(write=True) as connection:
            previous = self._replay(connection, key, "reserve", digest)
            if previous:
                return self._attempt(connection, previous["attempt_id"])
            if self._attempt(connection, attempt_id):
                raise AppError(
                    "AI_IDEMPOTENCY_CONFLICT", "本次AI请求已绑定原确认命令，请勿更换标识。", 409
                )
            budget = self._snapshot(connection)
            if expected_version != budget["settings_version"] or currency != budget["currency"]:
                raise conflict()
            if live:
                self._live_reserve_check(connection, reserve_micros, currency)
            if (
                budget["blocked"]
                or budget["available_micros"] is None
                or budget["per_call_limit_micros"] == 0
                or budget["cycle_limit_micros"] == 0
                or reserve_micros > budget["per_call_limit_micros"]
                or reserve_micros > budget["available_micros"]
            ):
                raise AppError(
                    "AI_BUDGET_EXHAUSTED", "AI预算尚未可用或额度不足，本次没有派出。", 409
                )
            connection.execute(
                "INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?,NULL,'reserved','reserved',NULL,?)",
                (
                    attempt_id,
                    key,
                    request_digest,
                    purpose,
                    expected_version,
                    currency,
                    budget["period"],
                    reserve_micros,
                    self._now().isoformat(),
                ),
            )
            connection.execute(
                "INSERT INTO commands VALUES (?, 'reserve', ?, NULL, ?)", (key, digest, attempt_id)
            )
            return self._attempt(connection, attempt_id)

    def _required(self, connection, attempt_id):
        row = self._attempt(connection, str(attempt_id))
        if row is None:
            raise AppError("AI_JOB_NOT_FOUND", "没有找到这次AI请求。", 404)
        return row

    def mark_dispatched(self, attempt_id):
        with self._transaction(write=True) as connection:
            row = self._required(connection, attempt_id)
            if row["phase"] != "reserved":
                return False
            connection.execute(
                "UPDATE attempts SET phase='dispatched' WHERE attempt_id=?", (attempt_id,)
            )
            return True

    def close_unsent(self, attempt_id):
        with self._transaction(write=True) as connection:
            row = self._required(connection, attempt_id)
            if row["phase"] == "finished" and row["reason_code"] == "UNSENT":
                return row
            if row["phase"] != "reserved":
                raise conflict("这次请求可能已经派出，不能按未发送释放额度。")
            connection.execute(
                "UPDATE attempts SET phase='finished',charge_state='settled',actual_micros=0,"
                "reason_code='UNSENT' WHERE attempt_id=?",
                (attempt_id,),
            )
            return self._attempt(connection, attempt_id)

    def mark_unknown(self, attempt_id):
        with self._transaction(write=True) as connection:
            row = self._required(connection, attempt_id)
            if row["phase"] == "reserved":
                raise conflict("尚未派出的请求应按未发送处理，不能伪装为已发送。")
            if row["phase"] != "finished":
                connection.execute(
                    "UPDATE attempts SET phase='unknown',charge_state='unverified',"
                    "reason_code='RESULT_UNKNOWN' WHERE attempt_id=?",
                    (attempt_id,),
                )
            return self._attempt(connection, attempt_id)

    def settle(self, attempt_id, actual_micros, *, block_reason=None):
        money(actual_micros, nullable=True)
        if block_reason not in (None, "USAGE_OVER_BOUND", "USAGE_INVALID"):
            raise AppError("VALIDATION_ERROR", "停止原因不在允许范围。", 422)
        with self._transaction(write=True) as connection:
            row = self._required(connection, attempt_id)
            if row["charge_state"] == "settled":
                if row["actual_micros"] != actual_micros:
                    raise conflict("这次费用已核对，不能用不同金额重复结算。")
                return row
            if row["phase"] == "reserved":
                raise conflict("未派出的请求不能计为服务费用。")
            uncertain = actual_micros is None
            over = not uncertain and actual_micros > row["reserve_micros"]
            reason = (
                block_reason
                or ("COST_OVER_BOUND" if over else "NO_USAGE" if uncertain else None)
            )
            connection.execute(
                "UPDATE attempts SET phase='finished',actual_micros=?,charge_state=?,reason_code=? "
                "WHERE attempt_id=?",
                (
                    actual_micros,
                    "unverified" if uncertain else "settled",
                    reason,
                    attempt_id,
                ),
            )
            # A trusted-but-over-bound or unusable usage keeps the fee and stops the live feature.
            if over or block_reason is not None:
                connection.execute("UPDATE settings SET blocked=1 WHERE id=1")
            return self._attempt(connection, attempt_id)

    def recover(self):
        if not self._present():
            return
        with self._transaction(write=True) as connection:
            # A durable dispatch marker is a prerequisite for any transmission.
            # A merely reserved attempt is therefore known not to have left.
            connection.execute(
                "UPDATE attempts SET phase='finished',charge_state='settled',actual_micros=0,"
                "reason_code='UNSENT' WHERE phase='reserved'"
            )
            connection.execute(
                "UPDATE attempts SET phase='unknown',charge_state='unverified',"
                "reason_code='INTERRUPTED' WHERE phase='dispatched'"
            )
