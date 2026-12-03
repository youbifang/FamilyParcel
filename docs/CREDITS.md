# 致谢 / Credits

FamilyParcel 的**核心业务逻辑均为本项目原创自研**：权限与邀请码体系、分组隔离与私密空间、取件码去重与状态机、存放点识别、六渠道通知、留言已读、采集器抓取器与解析器、人工协助验证等，未基于任何现成开源项目改造。

以下是本项目**重点依赖**的第三方开源项目与基础设施。项目能跑起来，离不开它们的工作。

---

## 核心框架与运行时

| 项目 | 用途 | 许可 | 来源 |
| --- | --- | --- | --- |
| **FastAPI** | 后端 HTTP 框架，承载全部 API 与静态托管 | MIT | https://github.com/fastapi/fastapi |
| **React 19** | 前台与后台 UI 框架 | MIT | https://github.com/facebook/react |
| **Vite** | 前后端构建工具 | MIT | https://github.com/vitejs/vite |
| **Tailwind CSS v4** | 全站样式系统 | MIT | https://github.com/tailwindlabs/tailwindcss |
| **SQLAlchemy 2.x** | 数据访问层与多数据库方言抽象 | MIT | https://github.com/sqlalchemy/sqlalchemy |
| **Uvicorn** | ASGI 服务器 | BSD-3-Clause | https://github.com/encode/uvicorn |

## 采集器（关键能力）

| 项目 | 用途 | 许可 | 来源 |
| --- | --- | --- | --- |
| **Playwright** | 采集器核心：无头浏览器登录、页面抓取、二维码截图、CDP 实时画面 | Apache-2.0 | https://github.com/microsoft/playwright |

> 采集器容器直接基于微软官方镜像 `mcr.microsoft.com/playwright/python`。各电商平台的取件码解析逻辑为本项目自研，未使用第三方爬虫框架。

## 验证码

| 项目 | 用途 | 许可 | 来源 |
| --- | --- | --- | --- |
| **captcha** (lepture) | 图形验证码生成 | MIT | https://github.com/lepture/captcha |
| **slider-captcha-js** | 滑块验证码前端组件（校验在服务端自研实现） | MIT | https://github.com/AmazingDevTeam/slider-captcha-js |

## 数据库驱动

| 项目 | 用途 | 许可 | 来源 |
| --- | --- | --- | --- |
| **psycopg 3** | PostgreSQL 驱动 | LGPL-3.0 | https://github.com/psycopg/psycopg |
| **PyMySQL** | MySQL / MariaDB 驱动 | MIT | https://github.com/PyMySQL/PyMySQL |
| **pymssql** | SQL Server 驱动 | LGPL-2.1 | https://github.com/pymssql/pymssql |
| **python-oracledb** | Oracle 驱动 | UPL / Apache-2.0 | https://github.com/oracle/python-oracledb |

---

## 外部服务（非代码依赖）

通知功能通过对接以下第三方服务的公开接口实现，本项目未引入其 SDK：Bark、Telegram Bot API、企业微信机器人、钉钉机器人，以及标准 SMTP 邮件与自定义 Webhook。

---

以上项目的版权与商标归各自作者所有。感谢开源社区让这个项目成为可能。
