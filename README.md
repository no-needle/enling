# 恩零多平台自动化

[查看各应用的输入、输出和上下游交接](applications/输入输出.md)

> 从应用 1.9.0 起，环境变量按应用隔离。旧共享配置示例仅适用于历史版本，请先阅读[独立应用配置与发布](docs/独立应用配置与发布.md)。

开发新应用先读[恩零应用开发规范](docs/恩零应用开发规范.md)，维护现有应用参照[存量应用规范对照表](docs/存量应用规范对照表.md)。

恩零将飞书商品资料、设备调度和平台上架串成一条任务链。生产使用 Docker Compose 部署 Server 和管理端，独立 Windows Worker 执行浏览器任务。管理后台、Worker 和飞书工作流经外层 Nginx 和内网穿透访问同一个 HTTPS 入口。 [生产管理后台](https://taskhub.waai.space/)

开发 Server 使用 [taskhub_server/.env.example](taskhub_server/.env.example)，完整 Worker 使用 [scheduler/.env.example](scheduler/.env.example)。每个源码应用仅加载自身目录的 `.env`。自动化测试使用独立 SQLite。生产调度状态保存到 MySQL 专用库，Redis 负责实时通知和唤醒领单。

## 本机执行任务

独立应用和已安装的签名插件统一由 `python -m taskhub_sdk run` 执行。先列出任务，再用自带的离线示例检查配置。

```powershell
python -m pip install --no-deps -e .
python -m taskhub_sdk list
python -m taskhub_sdk run applications/pdd_crawler/jobs/preview.example.json
```

示例的 `payload.dry_run` 已开启。更换任务文件前请核对写入和提交开关。常驻服务、登录和打包工具见[目录职责与依赖边界](docs/目录职责与依赖边界.md)。

## 从哪里开始

查找代码、判断旧目录能否移除时，先看[目录职责与依赖边界](docs/目录职责与依赖边界.md)。

- **生产机日常操作** → [查看当前配置、启动服务、拉取更新](docs/TaskHub环境安装与部署.md#quick-start)
- **首次部署或增加设备** → [按机器安装与配置](docs/TaskHub环境安装与部署.md) · [直接安装 Worker](docs/TaskHub环境安装与部署.md#worker) · [虚拟内网和 SSH](docs/虚拟内网与Windows-SSH接入.md)
- **生产上线** → [Docker、数据库、域名与备份](docs/TaskHub环境安装与部署.md#server) · [生产变量模板](deploy/docker/compose.env.example) · [反向代理示例](deploy/nginx/taskhub.waai.space.conf.example)
- **升级和排障** → [批次更新](docs/TaskHub环境安装与部署.md#发起批次) · [排队和设备诊断](docs/TaskHub环境安装与部署.md#checks)
- **本地开发和测试** → [开发 MySQL、Redis 与测试 SQLite](docs/TaskHub环境安装与部署.md#开发环境) · [网关与鉴权](taskhub_server/README.md)

- **运营建任务**见 [飞书工作流创建恩零任务](docs/飞书工作流创建TaskHub任务.md) 和 [任务节点与上下游协议](docs/任务节点与上下游协议.md)。
- **开发新任务**见 [RPA 脚本开发配置指南](docs/爬虫与RPA脚本开发配置指南.md) 和 [公共模块使用手册](docs/公共模块使用手册.md)。想先了解各模块职责，可读 [项目模块总览](docs/模块功能与使用手册.md)。
- **平台入口**可查 [抖店](sdks/doudian/src/doudian/docs/README.md)、[天猫](sdks/tmall/src/tmall/docs/PUBLISH.md)、[拼多多](sdks/pdd-publish/src/pdd/docs/README.md)、[边界 BI](sdks/bianjie/src/bianjie/docs/README.md) 和 [快手小店](sdks/kwai-collect/src/kwaixiaodian/docs/README.md)。

## 项目结构

| 要做的事 | 从哪里开始 |
| --- | --- |
| 开发独立应用 | [applications](applications/README.md) 管理入口、编排和表单。[应用依赖清单](applications/DEPENDENCIES.md) 可查每个 ZIP 携带的模块 |
| 开发签名插件 | [applications](applications/) 通过 app.json 的 delivery 字段声明签名交付，按[插件入门](docs/恩零插件入门.md)构建和分发 |
| 修改共用业务或平台接口 | [独立 SDK](sdks/README.md) 分别维护共享业务规则、平台协议和公共能力 |
| 维护调度中心 | [管理前端](web/taskhub-admin/src/) 调用 [Server](taskhub_server/app/)，任务协议与工作流声明在 [taskhub_contracts](sdks/contracts/src/taskhub_contracts/) |
| 排查设备执行 | [scheduler](scheduler/) 负责完整 Worker 领单与回执，[taskhub_sdk](sdks/runtime/src/taskhub_sdk/) 选择运行版本，[轻量执行器](scripts/lite_executor.py) 专领插件任务 |
| 组装与发布 | [sdks](sdks/README.md) 声明文件和依赖，[bundles](deploy/bundles/README.md) 组合应用版本，[scripts](scripts/) 构建发行包，[deploy](deploy/) 保存部署配置 |

[运行链路与目录职责](docs/目录职责与依赖边界.md) · [模块化应用与部署](docs/模块化应用与部署.md) · [任务命令与迁移](applications/TASKS.md)

## 同一设备并行准备和上架

在「应用管理 → 编辑 → 全局并发上限」填写正整数，默认每个应用 1 个，所有 Worker 共享这个额度。例如飞书准备设为 30，10 台空闲设备各有 3 个名额时，可以同时准备 30 件商品。设备管理中的最大并发数另行限制单机全部任务，默认 3。每件商品依然要等自己的准备任务成功才会生成上架任务。准备阶段查询飞书，素材压缩包仍在上架阶段下载。

抖店、天猫和拼多多在同一设备合计最多运行一个上架任务，避免抢占浏览器。普通任务合计最多 8 个，另预留一个上架名额。每个 Worker 最多同时监护 9 个任务，每台设备仅启动一个 Scheduler。调低上限只影响后续领取，取消任务只终止对应的子进程。

「立即执行」仅给本次领取加急，仍受设备、账号、维护和并发限制。悬停「排队中」查看原因。普通任务重启确认后重新入队，上架任务中断且结果不明时先核对平台和飞书商品 ID，避免重复发布。

先升级 Server 和 Web，再升级 Worker。新旧版本混用时可能仍串行。已有 MySQL 库需允许新增 `apps.max_concurrency` 和 `dispatch_tasks.manual_run`。

## 开发机本地联调

按[开发环境](docs/TaskHub环境安装与部署.md#开发环境)开三个终端。`python -m taskhub_sdk list` 可以查看任务。抖店和天猫示例可真实提交，试跑前检查最终参数。

## MeshCentral 远程桌面

[生产容器部署](docs/TaskHub环境安装与部署.md#可选-meshcentral) · [原生 Windows 联调](docs/TaskHub环境安装与部署.md#原生-windows-联调) · [安装并绑定 Mesh Agent](docs/TaskHub环境安装与部署.md#安装并绑定-mesh-agent)

## 测试与历史资料

本地常用测试入口为 `python -m pytest -q`。数据库、设备和平台的正式验收分别按生产部署和业务指南执行，已有平台命令应先核对是否会写飞书、上传素材或保存商品。

仓库的 [开发约定](AGENTS.md) 涵盖公共模块修改、凭据和 Git 工作流；[风控说明](docs/风控说明.md) 用于理解现有业务调用的限制。`docs/superpowers/specs/` 中的设计稿，以及按日期保存的开发记录，按历史背景查阅。生产运行参数以[当前生产手册](docs/TaskHub环境安装与部署.md#server)和仓库实际配置为准。

## 恩零 Windows 桌面执行器

参考[客户端安装与设备绑定](docs/轻量执行器.md)和[企业套件发布](docs/恩零插件入门.md)。Windows x64 离线安装器内置 Python 和依赖，ZIP 版在安装时下载依赖。桌面端使用 pystray（系统托盘）和 Pillow（图标），使用 Python 自带的 tkinter（桌面表单）、winreg（当前用户启动项）和 msvcrt（单实例锁），不向服务器引入桌面依赖。
