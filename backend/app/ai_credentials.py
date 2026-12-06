"""Per-data-directory Windows credentials; no files, enumeration or network IO.

An empty record retains a random generation, including after clearing the key.
Every operation reloads and validates it while holding the same OS mutex.
Injected stores are for isolated tests; production never falls back to plaintext.
"""

import ctypes
import hashlib
import json
import os
import threading
from contextlib import contextmanager, nullcontext
from ctypes import wintypes
from pathlib import Path
from uuid import UUID, uuid4

from backend.app.errors import AppError

MAX_BLOB_BYTES = 2560
WINDOWS_SUPPORTED = os.name == "nt"
_THREAD_LOCK = threading.RLock()
# The Local\ mutex below only serializes one logon session, while Persist2 credentials can be read
# by every session of the same user. A byte-range lock on a file inside the trusted data directory
# closes that gap without adding secrets, enumeration or a second credential target. Old builds
# ignore the file, so the on-disk layout stays compatible.
LOCK_FILE_NAME = ".pgo-credentials.lock"
LOCK_TIMEOUT_SECONDS = 3.0


def _unavailable():
    return AppError("AI_CREDENTIAL_UNAVAILABLE", "本机安全凭据暂时不可用，已停止操作。", 503)


def _valid_generation(value):
    if not isinstance(value, str):
        return False
    try:
        parsed = UUID(value)
        return str(parsed) == value and parsed.version == 4
    except ValueError:
        return False


def _valid_key(value):
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 512
        and all(33 <= ord(character) <= 126 for character in value)
    )


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate credential field")
        result[key] = value
    return result


@contextmanager
def _cross_session_lock(directory):
    """Serialize writers from *other logon sessions* of the same user for one data directory.

    Windows byte-range locks are per file handle and are honoured across sessions, so this pairs
    with the session-scoped mutex above. The file is created once, holds no data and is never
    deleted; a timeout surfaces as the usual "store unavailable" 503.
    """
    if not WINDOWS_SUPPORTED:
        yield
        return
    import msvcrt
    import time

    directory.mkdir(parents=True, exist_ok=True)
    handle = os.open(directory / LOCK_FILE_NAME, os.O_CREAT | os.O_RDWR)
    acquired = False
    try:
        deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
        while True:
            try:
                msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
                acquired = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    # Anonymous on purpose: the caller only sees the fixed "unavailable" copy.
                    raise _unavailable() from None
                time.sleep(0.05)
        yield
    finally:
        try:
            if acquired:
                msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(handle)


@contextmanager
def _windows_mutex(name):
    api = ctypes.WinDLL("kernel32.dll", use_last_error=True)
    api.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    api.CreateMutexW.restype = wintypes.HANDLE
    api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    api.WaitForSingleObject.restype = wintypes.DWORD
    api.ReleaseMutex.argtypes = [wintypes.HANDLE]
    api.ReleaseMutex.restype = wintypes.BOOL
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.CloseHandle.restype = wintypes.BOOL
    handle = api.CreateMutexW(None, False, name)
    if not handle:
        raise _unavailable()
    owns = False
    try:
        outcome = int(api.WaitForSingleObject(handle, 3000))
        # WAIT_ABANDONED grants ownership too. Callers always reload and fully
        # validate persisted state; they never trust an interrupted owner's cache.
        owns = outcome in (0, 128)
        if not owns:
            raise _unavailable()
        yield
    finally:
        try:
            if owns and not api.ReleaseMutex(handle):
                raise _unavailable()
        finally:
            if not api.CloseHandle(handle):
                raise _unavailable()


class _Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(wintypes.BYTE)), ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR),
    ]


class _WindowsStore:
    def __init__(self):
        self._api = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
        pointer = ctypes.POINTER(_Credential)
        self._api.CredReadW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(pointer),
        ]
        self._api.CredReadW.restype = wintypes.BOOL
        self._api.CredWriteW.argtypes = [pointer, wintypes.DWORD]
        self._api.CredWriteW.restype = wintypes.BOOL
        self._api.CredFree.argtypes = [ctypes.c_void_p]
        self._api.CredFree.restype = None

    def read(self, target):
        pointer = ctypes.POINTER(_Credential)()
        if not self._api.CredReadW(target, 1, 0, ctypes.byref(pointer)):
            if ctypes.get_last_error() == 1168:  # ERROR_NOT_FOUND
                return None
            raise _unavailable()
        try:
            value = pointer.contents
            if (
                value.Type != 1 or value.Persist != 2
                or value.TargetName != target or value.AttributeCount != 0
                or not 0 < value.CredentialBlobSize <= MAX_BLOB_BYTES
                or not value.CredentialBlob
            ):
                raise _unavailable()
            return ctypes.string_at(value.CredentialBlob, value.CredentialBlobSize)
        finally:
            self._api.CredFree(pointer)

    def write(self, target, blob):
        if not 0 < len(blob) <= MAX_BLOB_BYTES:
            raise _unavailable()
        backing = (wintypes.BYTE * len(blob)).from_buffer_copy(blob)
        value = _Credential(
            Type=1, TargetName=target, Comment="PersonalGrowthOS DeepSeek credential",
            CredentialBlobSize=len(blob), CredentialBlob=backing,
            Persist=2, UserName="PersonalGrowthOS",
        )
        if not self._api.CredWriteW(ctypes.byref(value), 0):
            raise _unavailable()


class Credentials:
    def __init__(self, data_directory, store=None):
        directory = Path(data_directory)
        if not directory.is_absolute():
            raise ValueError("A trusted absolute data directory is required")
        self._directory = directory.resolve()
        identity = os.path.normcase(str(self._directory)).encode("utf-8")
        self._identity = hashlib.sha256(identity).hexdigest()
        self._target = "PersonalGrowthOS/DeepSeek/" + self._identity
        self._native = store is None
        self._store = store
        self._supported = not self._native or WINDOWS_SUPPORTED

    @contextmanager
    def _access(self):
        if not self._supported:
            raise _unavailable()
        try:
            with _THREAD_LOCK:
                mutex = (
                    _windows_mutex("Local\\PersonalGrowthOS.credentials." + self._identity)
                    if self._native else nullcontext()
                )
                # Session-scoped mutex first, then the cross-session file lock: same order always,
                # so two writers can never deadlock against each other.
                cross_session = (
                    _cross_session_lock(self._directory) if self._native else nullcontext()
                )
                with mutex, cross_session:
                    if self._store is None:
                        self._store = _WindowsStore()
                    yield
        except AppError:
            raise
        except Exception:
            # Neither store exceptions nor their context/values reach the UI.
            raise _unavailable() from None

    def _load(self):
        blob = self._store.read(self._target)
        if blob is None:
            value = self._new_record(None)
            self._write(value)
            return value
        if not isinstance(blob, bytes) or not 0 < len(blob) <= MAX_BLOB_BYTES:
            raise _unavailable()
        try:
            value = json.loads(blob.decode("utf-8"), object_pairs_hook=_unique_object)
        except (UnicodeError, ValueError):
            raise _unavailable() from None
        if (
            not isinstance(value, dict)
            or set(value) != {"schema_version", "target_hash", "generation", "key"}
            or type(value["schema_version"]) is not int or value["schema_version"] != 1
            or value["target_hash"] != self._identity
            or not _valid_generation(value["generation"])
            or (value["key"] is not None and not _valid_key(value["key"]))
        ):
            raise _unavailable()
        return value

    def _new_record(self, key):
        return {
            "schema_version": 1, "target_hash": self._identity,
            "generation": str(uuid4()), "key": key,
        }

    def _write(self, record):
        blob = json.dumps(record, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
        if len(blob) > MAX_BLOB_BYTES:
            raise _unavailable()
        self._store.write(self._target, blob)

    @staticmethod
    def _status(record):
        return {
            "has_credential": record["key"] is not None,
            "credential_generation": record["generation"], "supported": True,
        }

    @staticmethod
    def _check_generation(record, expected):
        if not _valid_generation(expected):
            raise AppError("AI_CREDENTIAL_INVALID", "凭据配置身份无效，请刷新设置。", 422)
        if record["generation"] != expected:
            raise AppError(
                "CREDENTIAL_GENERATION_CONFLICT", "凭据已在别处更新，请刷新后重新核对。", 409,
            )

    def status(self):
        if not self._supported:
            return {
                "has_credential": False, "credential_generation": "unsupported",
                "supported": False,
            }
        with self._access():
            return self._status(self._load())

    def replace(self, key, expected_generation):
        if key is not None and not _valid_key(key):
            raise AppError(
                "AI_CREDENTIAL_INVALID", "Key须为1至512个可见ASCII字符，不能包含空白。", 422,
            )
        if not _valid_generation(expected_generation):
            raise AppError("AI_CREDENTIAL_INVALID", "凭据配置身份无效，请刷新设置。", 422)
        with self._access():
            self._check_generation(self._load(), expected_generation)
            record = self._new_record(key)
            self._write(record)
            return self._status(record)

    def read(self, expected_generation):
        if not _valid_generation(expected_generation):
            raise AppError("AI_CREDENTIAL_INVALID", "凭据配置身份无效，请刷新设置。", 422)
        with self._access():
            record = self._load()
            self._check_generation(record, expected_generation)
            if record["key"] is None:
                raise AppError("AI_CREDENTIAL_MISSING", "尚未保存本机API Key。", 422)
            return record["key"]
