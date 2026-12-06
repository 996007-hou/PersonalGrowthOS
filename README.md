# PersonalGrowthOS

PersonalGrowthOS 是一款面向个人学习与成长的本地应用。它把目标、课表、日计划和成长记录放在一起，帮助你根据实际进度调整下一步行动。

- 将学习目标拆成可执行的任务，结合课表安排每天的学习时间。
- 导入课表或手动管理固定日程，在周历中查看计划。
- 记录执行结果，回顾进度并调整后续安排。
- 在本机保存数据，并使用应用内的备份与恢复功能。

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
