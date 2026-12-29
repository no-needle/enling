# pdd 样例数据

| 文件 | 用途 |
|------|------|
| `goods_commit.example.json` | 商品提交接口 `POST /glide/mms/goodsCommit/action/edit` 的请求体样例，**157 字段**，与 2026-11-26 抓包结构逐键一致 |
| `../../../applications/pdd_publish/jobs/pdd_publish.example.json` | 任务入参样例（`python -m taskhub_sdk` 的唯一入参格式） |

复制成 `.local.json` 改值；`*.local.json` 已在 `.gitignore` 里。

## 三个"签名"字段：实测都不需要

2026-11-26 用抓包原件做了 4 组对照，全部 `success: true`：

| 变体 | `validate_message` | `crawlerInfo` | 结果 |
|------|--------------------|---------------|------|
| A | 抓包原值 | 有 | ✅ success |
| B | **空** | **空** | ✅ **success** |
| C | 空 | 有 | ✅ success |
| D | 抓包原值 | 空 | ✅ success |

结论：`POST /glide/mms/goodsCommit/action/edit` 对这三个字段**零校验**。
样例里已经把它们清空——不是占位符，是真的留空就能提交。

至于它们原本的用途：`goods_commit_id`（样例里的 `207229071365`）被服务端称为
**「商品编辑版本号」**（`submit` 接口缺它会报 `2000000 商品编辑版本号为空`），
`validate_message` / `validate_message_v2` 大概率是配套的乐观锁指纹，服务端
在「整包回传」模式下选择不强制校验。当前不需要为它们去抓任何接口。

## 字段结构踩坑（这些会报 4000000）

`4000000 请求method,argument,body错误` **不是业务校验**，是 JSON 类型/结构不被接受。
业务校验是 `2000000` 或 `100027` 那一类，会带具体中文原因。

| 字段 | 错误写法 | 正确写法 | 现象 |
|------|----------|----------|------|
| `gallery` | `["https://...jpeg"]` | `[{"type": 1, "url": "https://...jpeg"}]` | 字符串数组直接 **4000000** |
| `gallery[].type` | `"jpg"`（字符串） | `1`（整数，最小 1） | 字符串报 4000000；`0` 报 `2000000 最小不能小于1` |
| `skus[].spec` | `"S码 0-6个月"` | `""`（单 SKU 留空） | 填中文直接 **4000000** |
| `image_url` | — | 字符串即可 | `pfs.pinduoduo.com` 与 `img.pddpic.com` 两种域名都通过 |
| `skus[].thumb_url` | — | 字符串即可 | 同上 |

图片地址两种域名实测都能过：`pfs.pinduoduo.com`（上传入口直接给的）和
`img.pddpic.com`（平台素材 CDN）。不需要为了换域名重新上传。

## 错误码对照（实测）

| 错误码 | 含义 | 触发条件 |
|--------|------|----------|
| `1000000` | 成功 | — |
| `3000000` | 参数校验失败 | 缺 `goods_commit_id` 等必填 |
| `4000000` | 请求 method/argument/body 错误 | JSON 类型或结构不对（如上表） |
| `2000000` | 业务校验失败（带中文原因） | `type` 小于 1、`商品编辑版本号为空` 等 |
| `100027` | 商品字段缺失 | `商品标题必须填写` |
| `43001` | 会话已过期 | `PASS_ID` 失效 |
| `48143` | 非法请求 | `anti-content` 过期/重放 |
| `40010` | 未知 URL | 路径不存在 |
| `54001` | 操作太过频繁 | 打太快，需节流 |

## 单位与类型约定（踩过的坑）

| 字段 | 单位 / 类型 | 说明 |
|------|-------------|------|
| `price` / `market_price` | **分**，整数 | `2990` = 29.90 元 |
| `price_in_yuan` / `market_price_in_yuan` | **元**，字符串 | `"29.9"`，要和上面的分对齐 |
| `shipment_limit_second` | 秒 | `172800` = 48 小时 |
| `weight`（商品级） | **字符串** | `"500"` |
| `weight`（SKU 级） | **数字** | `500`，同级两个字段类型不一样，别抄错 |
| `quantity_delta` | 整数 | SKU 库存增量；新建商品填实际库存 |
| `cat_ids` | 四级整数数组 | `[19298, 19299, 19301, 0]`，最后一位 `0` = 该级未细分 |
| `cats` | 四级名称数组，末位可为 `null` | 与 `cat_ids` 一一对应 |
| `two_pieces_discount` | 百分比整数 | `95` = 两件 95 折 |
| `service_time` | 毫秒时间戳 | 抓包固定值，实际应取当前时间 |

## 哪些字段跟类目走

`goods_properties` 里每条都是 `{template_pid, template_module_id, ref_pid, pid, vid, content}`，
**`template_pid` / `ref_pid` / `pid` 由类目决定**，不能跨类目复用。样例是「婴童尿裤 → 布尿裤」这条线：

| pid | template_pid | ref_pid | 含义（按样例填的值） |
|-----|--------------|---------|---------------------|
| 5 | 121407 | 310 | 品牌 → `哇爱` |
| 55 | 121408 | 753 | 材质 → `棉` |
| 16 | 205135 | 2083 | 尺码 → `S码` |
| 176 | 654783 | 1885 | 适用月龄 → `0-6个月` |
| 40 | 654789 | 2438 | 适用人群 → `新生儿` |

换类目后必须重新抓一次 `goods_properties`，这五个 `template_pid` 全部会变。

## 样例里的真实值

大部分是编的，只有两个是实测有效：

- `cost_template_id: 544142245494784` —— 从抓包抄的，是你店铺真实存在的运费模板
- `image_url` / `gallery` / `skus[].thumb_url` 里的图片地址 —— 2026-11-26 通过 `pdd.galerie` 真上传成功拿到的，可以直接在浏览器打开

其余（`goods_id`、`goods_commit_id`、`propertys_tid`）是抓包里的原值，换商品时要改成你自己的。

## 怎么用

```powershell
cd C:\Users\A\work\waai_automation
copy pdd\docs\examples\goods_commit.example.json pdd\.tmp\commit.local.json
# 改 goods_id / 三个签名 / 商品字段后：
py -3 -m pdd api post --path /glide/mms/goodsCommit/action/edit --json-file pdd\.tmp\commit.local.json --full
```

注意：`validate_message` 未替换成真实值前，提交一定被服务端拒。这份样例的定位是**字段字典 + 类型参考**，不是可直接跑的脚本。
