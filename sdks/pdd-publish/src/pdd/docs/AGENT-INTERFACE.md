# PDD 接口速查（给 agent 用）

> 这份文档是**索引和避坑**，不是 API 手册。
> 代码里已有详细注释，**改代码前先读对应模块的 docstring**，这里只讲跨模块的事和踩过的坑。
>
> 完整接口、运行命令和历史记录见 [拼多多接口手册](README.md)，生产入口及模块调用顺序见 [拼多多目录与流程](DIRECTORY-FLOW.md)。
>
> **类目与属性的线上实时解析见 [`CATALOG-ATTR-ONLINE.md`](./CATALOG-ATTR-ONLINE.md)**：`cat1List` / `categories?parentId=` / `template/mall` 三个接口的实测结构、字段映射、限流处置。

## 0. 三十秒定位

```
scheduler → applications.pdd_publish.main → auto_run → publish_from_task_params → GoodsDraft
```

常规新建或复用草稿时的保存顺序如下。

```
① 素材分流 → 按实际 SKU 核对规格图，忽略多图，缺图停止
② 飞书商品 → 重新查询属性模版表，核对属性模版名称
③ 有上架属性 → 创建或复用草稿，按拼多多实时类目模板核对属性名
④ 传图 → 没有待查属性的手工任务在传图后创建或复用草稿
⑤ goodsCommit/action/edit → 保存草稿（宽松校验）
⑥ decoration/commit/save → 默认保存详情楼层（有楼层时）
⑦ submit → 按 do_submit 正式提交（严格校验，要求先 save 过）
```

预检不通过返回 `ok=false`，具体原因在 `validation_error` 和 `block`。应用有记录 ID 且启用回写时，将「上架状态」写为「数据异常」，备注列出缺失项。不会把空草稿 ID 写到商品表。

任务参数 `dry_run: true` 生成请求体预览，不回写飞书，也不为查属性创建草稿。没有草稿 ID 时无法验证拼多多实时模板。`dry_run: false` 配合 `do_submit: false` 会保存草稿。详见 [预览请求和保存草稿](README.md#预览请求和保存草稿)。

## 1. 模块地图

| 要改什么 | 看哪个文件 |
|---|---|
| 加接口 / 改请求头 / 节流 | `platforms/pdd/client.py` |
| 加 CLI 子命令 | `pdd/cli.py`（注意末尾的 `ERROR_HINTS`） |
| 类目名 → cat_id | `platforms/pdd/category_online.py` 优先，`platforms/pdd/category.py` 和本地映射兜底 |
| 规格名 / 多 SKU 组合 | `platforms/pdd/spec.py` |
| 保存/提交/错误码 | `platforms/pdd/publish/commit.py`（`ERROR_HINTS` 在这里） |
| 载荷模板 | `platforms/pdd/publish/_template.py`（`BASE_BODY`） |
| 单笔编排和发布流水线 | `applications/pdd_publish/src/workflow.py`、`applications/pdd_publish/src/pipeline.py` |
| 飞书取数 | `applications/pdd_publish/src/feishu.py` + `domains/product/` |
| 属性中文名 → pid/vid | `platforms/pdd/attr.py`，本地映射兜底 |
| 素材/短标题 | `platforms/pdd/material.py` |
| 详情图楼层 | `platforms/pdd/decorate.py` |
| 商品列表/改价/上下架 | `platforms/pdd/goods_admin.py` |
| 登录态 | `platforms/pdd/login.py`、`pdd/session/` |

## 2. 接口清单

| 路径 | 用途 | 代码位置 |
|---|---|---|
| `POST /glide/v2/mms/edit/commit/create_new` | 建空壳，body `{}` | `commit.CREATE_PATH` |
| `POST /glide/v2/mms/edit/commit/copyGoodsCommit` | 从已有商品克隆提交单 | `commit.COPY_PATH` |
| `POST /glide/mms/goodsCommit/action/edit` | **保存草稿**（宽松） | `commit.COMMIT_PATH` |
| `POST /glide/v2/mms/edit/commit/submit` | **正式提交**（严格，需先 save） | `commit.SUBMIT_PATH` |
| `POST /glide/mms/goodsCommit/action/update_goods_commit_info` | 只改标题/短标题，比整包 edit 轻 | `commit.UPDATE_INFO_PATH` |
| `POST /glide/forward/gorse/mms/goods/decoration/commit/save` | 保存详情图楼层，常规流水线在 `edit` 后调用 | `decorate.DECORATION_SAVE_PATH` |
| `POST /glide/v2/mms/query/spec/name/list` | 类目可用规格名 | `spec.SPEC_NAME_PATH` |
| `POST /glide/v2/mms/query/spec/by/name` | 登记规格组 | `spec.SPEC_BY_NAME_PATH` |
| `POST /giraffe/mms/material/goodsMaterialInfo` | 查素材 | `material.GOODS_MATERIAL_PATH` |
| `POST /giraffe/mms/material/create` | 建素材（短标题 type=4） | `material.MATERIAL_CREATE_PATH` |
| `POST /galerie/business/get_signature` | 取上传签名 `bucket_tag=mms-goods-image` | — |
| `POST /vodka/v2/mms/query/display/mall/goodsList` | 商品列表（**探活最轻**） | `goods_admin.GOODS_LIST_PATH` |
| `POST /glide/v2/mms/price/adjust/adjust_in_list` | 列表改价 | `goods_admin.ADJUST_PRICE_PATH` |
| `POST /vodka/v2/mms/batchOnSale` / `batchOffSale` | 批量上下架 | `goods_admin.*` |

## 3. 错误码

**定义位置**：`commit.py` 的 `ERROR_HINTS`（最全）、`pipeline.py` 的 `ERROR_HINTS`、`cli.py` 尾部。

| 码 | 含义 | 怎么办 |
|---|---|---|
| `0` / `1000000` | 成功（两种都认） | — |
| `43001` | **会话过期** | 重新导入 Cookie。`login.SESSION_EXPIRED_CODES` 含 `43001/43002/40001` |
| `54001` | **频控**「操作太过频繁」 | 加间隔。client 层有 2s/5s/12s 退避 |
| `40002` | 短时风控 | 放慢到 ≥2s，别连续重试 |
| `4000000` | **body 结构/类型错** | 见第 4 节单位陷阱 |
| `3000000` | 缺必填参数（多半是 `goods_commit_id`） | — |
| `2000000` | 业务校验失败，看 `error_msg` 中文 | — |
| `600114` | 商品处于「编辑驳回」态 | 后台重新编辑提交一次解除，或换商品 |
| `600123` | 类目属性校验失败 | **先怀疑商品状态异常**，不一定是属性写错 |
| `610003` | submit 前必须先成功 save 一次 | 先解决 save 的错 |
| `1000132` | 素材中心短标题（8~20 字） | 读的是素材中心 `type=4(TITLE)` 记录，**不是** `tiny_name`。拼多多不上短标题，**客户端不补写**：遇到就联系类目运营 |
| `48143` | anti-content 无效 | 本接口实测不需要它，检查是否误传过期值 |
| `40010` | 接口路径不存在 | — |

**注意**：平台有些校验不走稳定错误码，只能靠 `error_msg` 文案判断（如「商品详情图数量必须在1-100张之间」）。`CommitError.hint()` 里做了文案识别。

## 4. 单位陷阱（4000000 的主因）

| 层级 | 字段 | 单位 | 类型 |
|---|---|---|---|
| 商品级 | `weight` | **kg** | **float** |
| SKU 级 | `skus[].weight` | **克** | **int** |
| SKU 级 | `multi_price` / `price` | **分** | int |
| SKU 级 | `multi_price_in_yuan` / `price_in_yuan` | **元** | **str** |
| 商品级 | `market_price` | **分** | int |
| 商品级 | `market_price_in_yuan` | **元** | **str** |
| SKU 级 | `spec` 单 SKU | **空字符串 `""`** | str |
| SKU 级 | `spec` 多 SKU | **对象数组** | list[dict] |
| `gallery[].type` | — | 1=主图 / 2=详情图 | int，**必须 ≥1** |

**每条价格都有「分」和「元」两份，必须同时填**：
- 只填分 → 显示成「1 分钱」
- 只填元 → 下单金额错

**三档价规则**（`pipeline._price_multipliers`）：

```
拼单价 multi_price  = 原价 × 2
单买价 price        = 原价 × 4
参考价 market_price = 原价 × 8
```

## 5. 属性：飞书 → pid/vid

飞书「属性模版表」只给**中文名 + 值**：

```python
{"品牌": "哇爱", "材质": "珊瑚绒", "包装": "简装"}
```

拼多多要的是 ID 数组：

```json
[{"template_pid": 342227, "template_module_id": 55533, "ref_pid": 310,
  "pid": 5, "vid": 14557, "value": "", "value_unit": "", "content": "哇爱"}]
```

**映射关系**（`platforms/pdd/data/property_map.json`）：

```
template_module_id  按类目固定，同类目所有属性共用
template_pid        按类目 + 属性变
pid / vid / ref_pid 跨类目稳定（品牌 pid 恒为 5，哇爱 vid 恒为 14557）
```

`_build_properties()` 按以下顺序取值。

1. `goods_properties` 显式透传
2. 用 `draco-ms/mms/template/mall` 返回的实时类目模板映射 `上架属性`
3. 用 `property_map.json` 映射 `上架属性`
4. 品牌单条兜底

## 6. 详情图与独立装修

素材包先取电脑主图首张作为详情第一张，再接详情切片。保存商品时，`gallery[]` 的 `type=2` 元素用于正式提交的详情图数量校验。流水线从能读取实际尺寸的图片组装 `decorationDetail`，保存草稿后默认调用 `pdd.decorate.save_image_floors` 写详情页楼层。`PDD_DETAIL_VIA_DECORATION=0` 可关闭独立接口。装修结果写入报告的 `decoration_save`。

同款铺货可用 `PublishOptions.clone_from` 继承源商品的详情图和素材，再局部更新。

```python
# 给源商品 goods_id 就走「克隆 → 部分更新 → 提交」
# 克隆体自带详情图/素材/短标题，submit 只传两个 ID
clone_from=源商品 goods_id
clone_commit_id=源提交单号    # 不带偶尔回 HTTP 500
```

装修保存接口的请求形态如下。

```python
# POST /glide/forward/gorse/mms/goods/decoration/commit/save
# body: {goods_id, goods_commit_id, decoration_floor_list: [{type:"image", content_list:[{img_url,height,width}]}]}
```

实测样本：19 个楼层，全 `type=image`，一层一张。

## 7. 已证伪的假设（别重复踩）

| 假设 | 结论 | 证据 |
|---|---|---|
| `anti-content` 必须带 | **不需要**。商品保存/提交实测不校验 | `commit.py:98` `48143` 那条 |
| `goods_desc` 能以 HTML 写入详情图 | `goods_desc` 是文字描述；详情图用 `gallery` 的 `type=2`，详情页楼层走装修 | 见第 6 节 |
| `detail_gallery/update` 接口能写详情图 | **404**，不存在 | — |
| 短标题改 `tiny_name` 就行 | **不行**，读的是素材中心 `type=4` 记录 | `commit.py:90` |
| 类目属性报错就是属性填错 | **多半是商品状态异常**（被驳回的空壳） | `commit.py:83` `600123` |
| 多 SKU 库存按总数均分 | 飞书每行有独立库存，**必须逐行取** | `pipeline._spec_row_index` |
| 聚水潭编码 = 主编码 + 后缀 | **每个 SKU 独立编码**，不能拼 | 用户确认 |
| 参考价 201 是 ×8 算的 | 那是**手填个例**，规则仍 ×8 | 用户确认 |

## 8. 属性联动

部分属性值依赖上一级选项。联动接口的抓包和接入状态见 [线上类目与属性说明](CATALOG-ATTR-ONLINE.md#35-属性联动接口已知但未接线)。

## 9. 调试手法

**探活（最轻的只读请求）**：

```python
cli.api_post("/vodka/v2/mms/query/display/mall/goodsList",
             json_body={"page": 1, "pageSize": 1})
# success=true 才算登录态有效
```

**看规则命中哪个类目**：

```python
ocr rules check applications/pdd_publish/src/pipeline.py   # 需要装 ocr
```

**跑单测**：

```bash
py -3 -m pytest tests/ -q -k "pdd or spec or feishu"
```

**登录态刷新**：

```bash
python -m pdd session list                          # 看账号
python -m pdd session refresh --list-shops          # 能刷哪些店
python -m pdd session refresh --shop 哇爱旗舰店 --force
python -m pdd session sync-browser --account 哇爱-旗舰店=9223  # 从 CDP 同步
python -m pdd session launch-chrome -A 哇爱-旗舰店 --port 9223 # 拉起带调试端口的 Chrome
```

**常见现象 → 原因**：

| 现象 | 原因 |
|---|---|
| 所有请求 `43001` | Cookie 过期，或落盘时把 15 个 Cookie 覆盖成 1 个 |
| 连续请求后 `54001` | 没加间隔，见 `client.DEFAULT_REQUEST_DELAY_RANGE_MS` |
| `4000000` | 单位/类型错，查第 4 节 |
| `submit` 报 610003 | 没先成功 save 一次 |
| 保存草稿成功但页面没变 | 草稿 vs 提交是两回事，`check_status` 不同 |

### 详情图 `file_id` 并发登记（2026-12-16；2026-12-19 连续失败中止）

默认关闭（`PDD_FILE_ID_ENABLED=0` 或未配置）。保留全部详情图 URL 和顺序，`file_id` 为 `null`，不调用 `file/create`，不影响白底图登记。报告 `file_id_registration` 记录 `skipped=true`、`detail_count` 和 `requested=0`。单独设置并发数不会启用登记。

仅在 `PDD_FILE_ID_ENABLED=1` 时使用以下登记逻辑。并发池可与 `create_new`、白底图登记重叠执行，再把 `url → file_id` 映射传给 `build_draft_from_task_params`。

- 默认并发 **1**：`PDD_FILE_ID_CONCURRENCY=1` 时不启动并发池，沿用 `build_draft_from_task_params` 原有串行登记；只有显式设为 2~4 才启动并发池。
- 2026-12-16 生产日志：2 并发 + 3s 启动间隔时 17 张详情图全部 `40002`，耗时 243s；根因是 `file/create` 限流阈值更严，且客户端内部 4 次重试叠加并发。现并发池默认请求间隔提高到 6000ms、关闭客户端内部重试。
- **连续失败熔断（2026-12-19）**：串行与并发登记路径都计数连续失败（不限错误码；成功一次清零）；连续 **3 次**详情图 `file_id` 登记失败即停止后续登记，pipeline 抛 `PublishError` 中止本次上架，Worker 把飞书状态回写为「数据异常」。并发池的 `aborted=true` / `abort_reason` 会在报告中保留，后续未执行的 URL 以 `error_code=FILE_ID_ABORTED` 记入失败列表。
- 账号级统一请求启动间隔：`PDD_FILE_ID_MIN_INTERVAL_MS`（默认沿用 `PDD_REQUEST_DELAY_MIN_MS`，否则 6000ms）。登记线程与主线程共享同一闸门；每个线程使用独立 Session，不共享主客户端 CookieJar。
- 非连续的单张失败只记入报告并继续；`file_ids` 按输入 URL 首次出现顺序排列，重复详情 URL 只请求一次。
- 报告新增步骤 `file_id_registration`，字段包括 `duration_sec`（登记池真实总耗时）、`requested`、`unique`、`registered`、`failed`、`concurrency`、`interval_ms`、`aborted`、`abort_reason`、`failure_samples`。
- `_step()` 自 2026-12-16 起把 `elapsed_sec` 记在当前步骤上（旧版错记在上一步，最后一步还可能被整单耗时覆盖）。

测试店验证步骤（在 2 并发已出现 40002 后，先不要直接上 3）：保持默认串行跑通后，再在独立测试店铺显式设置 `PDD_FILE_ID_CONCURRENCY=2`、`PDD_FILE_ID_MIN_INTERVAL_MS=8000`，检查报告 `file_id_registration` 的 `failures`、`aborted` 和日志中是否出现 `40002`/`54001`/`48143`；连续成功且无频控后再评估是否升到 3。

## 10. 相关文档

- [拼多多接口手册](README.md)
- [恩零 Docker 部署手册](../../../docs/恩零环境安装与部署.md#server)
- 抓包样本：`_template.py` 的 `BASE_BODY`（157 字段完整结构）
- 属性样本：`property_map.json` 的 `_meta.evidence`
