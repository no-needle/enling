"""只向抖店主命令登记类目参数，展示帮助时无需导入 Excel、飞书和拼多多客户端。"""

import argparse  # 子命令未指定会话时用 SUPPRESS 保留父命令收到的 --session。


def _add_arguments(subcommands):
    parser = subcommands.add_parser(
        "leimu", help="导出类目清单和属性模板，按需同步飞书",
        description="按中文类目生成抖店属性模板和原始 JSON。",
    )
    parser.add_argument(
        "-c", "--category", action="append", default=[], metavar="PATH",
        help="类目中文路径，可重复。例：'服装 > 女装 > 连衣裙' 或 '女装 > 连衣裙'；短名有歧义时写全路径。",
    )
    parser.add_argument(
        "-f", "--file", action="append", default=[], metavar="FILE",
        help="类目清单文件，可重复；支持 UTF-8 TXT（一行一个）或 JSON 数组。",
    )
    parser.add_argument("--all", action="store_true", help="遍历全部可用叶子类目并获取属性模板，支持缓存续跑")
    parser.add_argument("--catalog-only", action="store_true", help="只遍历并导出全部中文类目目录，不请求属性")
    parser.add_argument("--refresh-catalog", action="store_true", help="忽略已有类目目录，重新遍历类目树")
    parser.add_argument("--refresh", action="store_true", help="忽略已有属性缓存，重新调用 getSchema 并生成模板")
    parser.add_argument(
        "--feishu-sync", action="store_true",
        help="读取飞书源表：抖音且属性模版表为空的类目 → 抓取属性 → 目标空间建表 → 回填链接",
    )
    parser.add_argument(
        "--feishu-limit", type=int, default=None, metavar="N",
        help="仅处理源表中前 N 条待处理抖音类目，便于分批实测；省略时处理全部",
    )
    parser.add_argument(
        "--pdd-sync", action="store_true",
        help="拼多多同步：读取源表拼多多且属性模版表为空的类目 → 抓属性 → 拼多多模板空间建表 → 回填链接",
    )
    parser.add_argument(
        "--pdd-limit", type=int, default=None, metavar="N",
        help="仅处理源表中前 N 条待处理拼多多类目，便于分批实测",
    )
    parser.add_argument(
        "--pdd-crawl-only", action="store_true",
        help="拼多多只抓取属性并生成本地 JSON/Excel，不写目标表、不回填链接",
    )
    parser.add_argument("--pdd-account", default=None, help="拼多多账号别名；默认 PDD_ACCOUNT 或账号仓库 default")
    parser.add_argument("--pdd-session", default=None, help="拼多多 Session JSON；显式指定时优先于账号别名")
    parser.add_argument(
        "--pdd-cdp", default=None,
        help="拼多多独立 Chrome CDP；默认 PDD_CHROME_CDP 或 http://127.0.0.1:9223",
    )
    parser.add_argument("--pdd-goods-id", type=int, default=None, help="拼多多模板接口上下文商品ID（可选）")
    parser.add_argument("--pdd-commit-id", default=None, help="拼多多模板接口上下文提交单ID（可选）")
    parser.add_argument("-o", "--output-dir", default=None, help="输出目录；默认 platforms/doudian/leimu/output 或 DOUYIN_LEIMU_OUTPUT_DIR")
    parser.add_argument("--session", default=argparse.SUPPRESS, help="抖店 Cookie 会话 JSON；默认复用 doudian/.doudian_session.json")
    parser.add_argument("--shop", default=None, help="目标店铺名；省略时沿用 DOUDIAN_PUBLISH_SHOP 或当前登录店铺")
    parser.add_argument("--title", default="属性模板采集", help="getSchema 请求使用的商品标题上下文")
    parser.add_argument(
        "--image-url", action="append", default=[], metavar="URL",
        help="可选主图 URL，可重复；用于需要商品图片上下文的类目属性返回，不执行上传或提交。",
    )
    parser.add_argument("--interval", type=float, default=1.0, help="连续调用接口的间隔秒数，默认 1.0")
    # 保留子命令自己的帮助信息，缺少类目参数时只提示当前模块的用法。
    parser.set_defaults(leimu_parser=parser)
