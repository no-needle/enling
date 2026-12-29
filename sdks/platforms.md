# 平台 SDK 源码

这里维护平台客户端、会话、字段协议、类目与提交接口。决定何时提交、如何回写及任务失败时怎样处理的代码由应用和共享业务模块维护。

| 平台源码 | 应用代码 | 多应用共享 |
| --- | --- | --- |
| [抖店](doudian/) | [上架](../applications/doudian_publish/src/) 和 [审核](../applications/doudian_publish_check/main.py) | [回执和商品身份](../domains/doudian_publishing/) |
| [拼多多](pdd/) | [上架](../applications/pdd_publish/src/)、[采集](../applications/pdd_crawler/)、每日计划与单元 | [利润采集和看板](../domains/pdd_profit/) |
| [天猫](tmall/) | [上架、映射和回写](../applications/tmall_publish/src/) | [商品资料](../domains/product/) |
| [快手](kwaixiaodian/) | [首页](../applications/kwaixiaodian_video_collect/src/) 和 [分页](../applications/kwaixiaodian_video_page/src/) | [视频仓储和快照](../domains/kwai_video/) |
| [边界 BI](bianjie/) | [报表解析、字段定义和入库](../applications/bianjie_goods_overview/src/) | [采集仓储](../sdks/collection/src/taskhub_collection/) |

## 源码位置和导入名

主仓库保留五个同名 .py 入口，原 `python -m doudian`、`python -m pdd`、`python -m tmall`、`python -m kwaixiaodian` 和 `python -m bianjie` 继续可用。各平台的 cli.py、文档和工具已归入此处对应目录。抖店类目使用 `python -m doudian leimu`，源码在 platforms/doudian/leimu。拼多多映射和本地工具在 platforms/pdd 下。

## 设备迁移

- 公共配置仍放根 .env。平台配置复制 config/<平台>/.env.example 为同目录的 .env，类目配置使用 config/doudian/leimu/.env。load_envs 的平台名参数保持不变。
- 会话、设备库与多账号状态保存在 runtime/<平台>/。配置和状态均不进入独立包。显式指定的路径优先。
- 旧设备没有新配置时仍读取原平台 .env。新状态目录不存在且旧目录中有会话或设备库时，继续使用旧目录。迁移前停止该设备上的任务，完整转移该平台状态后再启动，避免两个版本分别写入新旧目录。
- 旧目录中的相对脚本路径、显式文件路径和外部环境变量需要同步更新。Worker 已安装版本自带运行库，切换到新版应用后才会使用新版路径逻辑。

在 Python 里继续使用 `from doudian.client import DoudianClient` 等原平台导入名。platforms 是源码目录，直接用 platforms 前缀导入会重复加载同一模块。独立安装时，构建器按 [SDK 清单](../sdks/README.md) 将此处的代码直接打包到对应模块路径，独立项目不依赖根目录的兼容入口。只有清单中的文件随包交付，例如边界 BI 的本机 Cookie 导入工具只供仓库 CLI 使用。

修改后运行 `python -m scripts.audit_app_dependencies` 检查导入方向、清单和实际归档，再验证使用该 SDK 的应用。共享业务层可以调用平台接口，平台 SDK 不得导入 domains、applications、Server、Worker 或其他平台。
