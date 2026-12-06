# PersonalGrowthOS

PersonalGrowthOS is a local-first learning planner that brings together class schedules, study goals, daily plans, and progress logs. It runs locally with Vue, FastAPI, and SQLite. This repository is the public showcase for an existing project.

## Planned Grok integration

I’d like to use the Grok API to turn selected study logs into a weekly review and propose catch-up sessions that fit the learner’s available time. The app would let the learner review and edit the suggestions before adding them to the schedule.

The [sample prompt](#可以在-grok-chat-试跑的示例) can be tried in Grok Chat today with fictional data. It asks Grok to turn a missed SQL exercise and two 30-minute openings into a plan to review JOINs and catch up on the exercise. The in-app API integration is planned.

## 项目介绍

PersonalGrowthOS 是一款面向个人学习与成长的本地应用。它把目标、课表、日计划和成长记录放在一起，帮助你根据实际进度调整下一步行动。

- 将学习目标拆成可执行的任务，结合课表安排每天的学习时间。
- 导入课表或手动管理固定日程，在周历中查看计划。
- 记录执行结果，回顾进度并调整后续安排。
- 在本机保存数据，并使用应用内的备份与恢复功能。

## Grok 应用场景：周复盘与补学排程

PersonalGrowthOS 已经能记录学习计划与完成情况。我计划接入 Grok API，让它把用户选中的记录整理成周复盘，并根据空闲时间给出可预览的补学方案。用户可以修改建议，再确认是否写入日程。

### 可以在 Grok Chat 试跑的示例

把下面的虚构数据和任务一起粘贴到 Grok Chat。

```text
你是学习计划助手。请根据以下记录做简短周复盘，并给出下周补学安排。

本周计划完成数据库练习 3 次，每次 30 分钟。实际完成 2 次。
两次练习都在 SQL JOIN 题上卡住，剩余一次练习尚未完成。
下周可用时间只有周二 19:00–19:30、周四 19:30–20:00。
先复习 JOIN，再补做剩余练习。每天最多安排 30 分钟。

输出 JSON，包含 summary、blockers 和 proposed_sessions。
每项 proposed_sessions 包含 day、start、duration_minutes 和 task。
只用给出的时间段，不编造完成记录或卡住的原因。
```

预期效果是指出完成了 2/3 次练习，将周二的 30 分钟用于复习 JOIN，周四的 30 分钟用于补做练习。此示例可在 Grok Chat 单独试跑。应用内的 Grok API 接入仍在计划中。

## 本地运行

需要 Windows、Python 3.12 和 Node.js 22.12 或更高版本。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-dev.ps1
```

打开浏览器访问 `http://127.0.0.1:5173`。前端和后端分别使用本机的 5173 和 8000 端口。目标、日程和记录等基础功能可直接使用，数据保存在本地 `data/` 目录。

## 项目结构

- `frontend/` 使用 Vue 3、TypeScript 和 Vite。
- `backend/` 使用 FastAPI 和 SQLite。
- `desktop/` 包含 Windows 桌面壳的 Tauri 源码。上面的步骤启动浏览器开发版，桌面安装器还需要独立的打包资源。

## 源代码许可

项目自有代码暂未采用通用开源许可证。已授予的[应用使用与库重组合权限](desktop/src-tauri/notices/APP-USE-AND-RECOMBINATION-PERMISSION.txt)及第三方组件各自的许可仍然适用。
