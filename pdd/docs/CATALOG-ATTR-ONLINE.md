# 类目与属性：线上实时解析

> 补充 `README.md` 没覆盖的部分。
> 最后更新：2026-12-05　适用模块：`pdd/category_online.py`、`pdd/attr.py`
>
> 这份文档解决两个此前靠人工维护的问题：**类目名怎么变 cat_id**、**飞书的中文属性怎么变拼多多要的 ID**。

---

## 0. 一句话

```
飞书「完整类目」A>B>C  ──category_online──▶  cat_id / cat_ids / cats
飞书「上架属性」{名:值} ──attr────────────▶  goods_properties[]
```

两条都走**线上实时接口**，本地 JSON 映射表已降级为离线兜底。

---

## 1. 为什么要换掉本地映射表

旧方案：`pdd/data/category_map.json` 手工维护「类目名 → cat_id」。

实测数据（2026-12-05）：

```
飞书商品表 927 条，涉及 24 种类目
本地表只能解析 13 种
缺的 11 种全是高频：

  待产用品            520 件   ← 没 ID
  产后护理用品        165 件   ← 没 ID
  儿童肚兜/肚围/护脐带  33 件
  哺乳喂养配件         17 件
  婴儿玩具 / 宝宝棉棒 / 宝宝耳勺 / 喂养杯 / 牙刷 / 沐浴盆 / 丝巾披肩头巾
```

**685 件（74%）因为查不到 cat_id 跑不了。**

`pdd/category.py` 原有的 `refresh_name_ids_from_goods()` 靠翻在售商品列表反推，只能覆盖「已经上架过」的类目，且要求 Chrome 开着 CDP（`127.0.0.1:9222`）。

---

## 2. 类目接口

### 2.1 两级接口

```
GET /vodka/v2/mms/cat1List                     → 全部一级类目
GET /vodka/v2/mms/categories?parentId=<父ID>    → 某父类目下的子类目
```

**实测 `cat1List` 返回 8 个一级类目**：

| cat_id | name |
|---|---|
| 19298 | 婴童尿裤 |
| 14740 | 婴童用品 |
| 14933 | 童鞋/婴儿鞋/亲子鞋 |
| 20645 | 模玩/动漫/周边/cos/桌游 |
| 14966 | 童装/婴儿装/亲子装 |
| 14697 | 奶粉/辅食/营养品/零食 |
| 15083 | 玩具/童车/益智/积木/模型 |
| 15356 | 孕产妇用品/孕妇装/营养 |

### 2.2 节点结构

```json
{
  "cat_id": 19299,
  "name": "布尿裤/尿垫",
  "parent_id": 19298,
  "level": 2,
  "leaf": null,
  "cat_id_1": 19298,
  "cat_id_2": null
}
```

- 末级节点 `leaf = 1`
- `cat_id_1` / `cat_id_2` 是祖先 ID，可直接拼 `cat_ids`
- `level` 是层级（1/2/3）

### 2.3 用法

```python
from pdd.category_online import resolve_online, cat_payload_online

# 完整路径（首选，3 次请求）
r = resolve_online(client, full_path="婴童尿裤>布尿裤/尿垫>布尿裤")
# {"cat_id": 19301,
#  "cat_ids": [19298, 19299, 19301, 0],
#  "cats": ["婴童尿裤", "布尿裤/尿垫", "布尿裤", None],
#  "path": "婴童尿裤>布尿裤/尿垫>布尿裤"}

# 三段分开给
r = resolve_online(client, level1="婴童尿裤", level2="布尿裤/尿垫", level3="隔尿床垫")

# 直接拿给 pipeline 用的形状
p = cat_payload_online(client, full_path="...")
```

**实测比对**：解析结果 `cat_ids = [19298, 19299, 19301, 0]` 与真实抓包 `cat_ids: [19298, 19299, 19301, 0]` **完全一致**。

### 2.4 路径切分规则（重要）

**只按 `>` 切层级**，斜杠 `/` 是类目名的一部分。

```
✓ 正确：只按 > 切
    "婴童尿裤>布尿裤/尿垫>布尿裤"
    → ["婴童尿裤", "布尿裤/尿垫", "布尿裤"]

✗ 错误：连 / 一起切
    → ["婴童尿裤", "布尿裤", "尿垫", "布尿裤"]
      然后拿「尿垫」去匹配「布尿裤/尿垫」的子类目 → 必然失败
```

类目名大量含斜杠：`布尿裤/尿垫`、`哺乳衣/月子服`、`奶粉/辅食/营养品/零食`、`童鞋/婴儿鞋/亲子鞋`。

### 2.5 名称匹配顺序

```
1. 完全相等
2. 归一后相等（去首尾空白、去「_拼多多」后缀、全角空格转半角）
3. 唯一包含（target in name）
4. 唯一被包含（name in target）
5. 都不中 → 报错，不猜
```

报错信息带完整候选：

```
「婴童尿裤」下没有「不存在的二级」；可选: 布尿裤/尿垫、拉拉裤、特护尿裤、婴儿游泳纸尿裤、纸尿片、纸尿裤
```

### 2.6 进程内缓存

```python
_L1_CACHE: list | None = None          # 一级只拉一次
_CHILD_CACHE: dict[int, list] = {}     # 每个父类目只拉一次

clear_cache()   # 换账号 / 要强制重拉时调
```

**不是落盘持久化**，进程重启就重拉。目的是连发 50 件同店商品时不要反复调 `cat1List` 撞限流。

实测：第 1 次解析 3 次请求，第 2 次同路径 0 次新增，换类目 2 次新增。

---

## 3. 属性接口

### 3.1 拉类目属性模板

```
GET /draco-ms/mms/template/mall?catId=&goodsCommitId=&goodsId=
```

**三个参数都必填**，少一个返回 `success=false`。

实测（catId=23205 口水巾）：

```json
{
  "success": true,
  "result": {
    "id": 42661,                    // ← propertys_tid
    "name": "口水巾(23205)",
    "cat_ids": [23205],
    "modules": [{
      "id": 55533,                  // ← template_module_id
      "module_id": 1,
      "propertys": [{
        "id": 342227,               // ← template_pid
        "name_alias": "品牌",        // 中文属性名
        "pid": 5,                   // ← pid
        "ref_pid": 310,             // ← ref_pid
        "required": true,
        "control_type": 1,          // 1=单选
        "values": {                 // Spring Page 包装！
          "content": [{"vid": 14557, "value": "哇爱"}],
          "total": 1, "pageable": {...}, "total_pages": 1
        },
        "goods_properties": [{      // 已填过的值（编辑态才有）
          "vid": 14557, "v_value": "哇爱", "ref_pid": 310
        }]
      }]
    }]
  }
}
```

**该类目的三个属性**：

| 属性名 | template_pid | pid | ref_pid | 必填 | 选项 |
|---|---|---:|---:|:--:|---|
| 品牌 | 342227 | 5 | 310 | ✅ | 哇爱 |
| 面料俗称 | 342228 | 7 | 349 | | 棉、珊瑚绒、天然彩棉、其它 |
| 包装方式 | 654515 | 147 | 677 | | 礼盒装、简装、定制装 |

### 3.2 字段映射

| 模板字段 | → goods_properties |
|---|---|
| `result.id` | `propertys_tid` |
| `modules[].id` | `template_module_id` |
| `propertys[].id` | `template_pid` |
| `propertys[].pid` | `pid` |
| `propertys[].ref_pid` | `ref_pid` |
| `values.content[].vid` | `vid` |
| `values.content[].value` | `content` |

**核对**：模板返回 `{"vid": 14557, "v_value": "哇爱", "ref_pid": 310}`，真实提交样本 `{"pid": 5, "vid": 14557, "content": "哇爱"}` — 完全对上。

### 3.3 用法

```python
from pdd.attr import (
    fetch_template, build_properties, template_tid, required_missing,
)

template = fetch_template(
    client, cat_id=23205,
    goods_commit_id=207970482008, goods_id=1038436832715,
)

props = build_properties(template, {"品牌": "哇爱", "面料俗称": "天然彩棉"})
# [{"template_pid": 342227, "template_module_id": 55533, "ref_pid": 310,
#   "pid": 5, "vid": 14557, "value": "", "value_unit": "", "content": "哇爱"}, ...]

tid = template_tid(template)                  # → 42661
missing = required_missing(template, props)   # → 未填的必填项名列表
```

**实测 `vid` 全部命中真实选项**：

```
哇爱       vid=14557   ✓
天然彩棉   vid=56800   ✓  ← 与真实抓包的 vid 完全一致
简装       vid=81282   ✓
```

### 3.4 三个必须知道的点

**① `template_pid` 随类目变化，绝不能硬编码**

同一个「品牌」属性：

```
口水巾类目（23205）：template_pid = 342227
婴童尿裤类目（19301）：template_pid = 121407
```

类目一换全错。必须每次从接口取。

**② `values` 是 Spring Page 包装**

```json
{"content": [...], "total": 4, "pageable": {...}, "total_pages": 1}
```

选项在 **`content`** 里。直接遍历 `values` 会拿到 `total` / `pageable` / `number` 这些噪音。

代码里 `value_options()` 已处理。

**③ 自由文本属性**

匹配不到选项时：`vid = 0`，值写进 `value` 和 `content` 两个字段。

```python
{"template_pid": ..., "vid": 0, "value": "自定义值", "content": "自定义值"}
```

### 3.5 属性联动接口（已知但未接线）

```
POST /draco-ms/mms/template/property/sub-property/v4
body: {"cat_id": 23205, "template_pid": 342228, "vid": 56800}
```

**语义**：选了某属性值之后，拉它联动出来的下级属性。

**实测结论**：

- `template_pid` **必填**，不给或给 0/-1 都返回 `success=false`
- 叶子属性返回 `{"template_module_vos": []}`（空数组）
- 加 `{"deep":1}` / `{"all":true}` / `{"recursive":true}` 都不行，**没有"一次拉全部"的能力**
- 同族路径 `/property/v4`、`/property/list/v4`、`/template/list/v4`、`/cat/property` 全部 `success=false`

**用途**：多级属性的第二步。要先拿到 `template_pid` 才能调，所以它不能替代 `template/mall`。

---

## 4. 集成点

### 4.1 `pipeline.py` 里怎么接的

**类目**（`build_draft_from_task_params` 开头）：

```python
if client is not None and not _first(task, "cat_id", "类目ID", default=0):
    path_text = _first(task, "完整类目", "类目路径", "cat_path", default="")
    lv1 = _first(task, "1级类目", "一级类目")
    lv2 = _first(task, "2级类目", "二级类目")
    lv3 = _first(task, "3级类目", "三级类目")
    if path_text or (lv1 and lv2):
        resolved = cat_payload_online(client, full_path=path_text,
                                      level1=lv1, level2=lv2, level3=lv3)
        task["cat_id"]  = resolved["cat_id"]
        task["cat_ids"] = resolved["cat_ids"]
        task["cats"]    = resolved["cats"]
```

**属性**（`_build_properties` 的优先级）：

```python
1. goods_properties                  # 抓包透传，最稳
2. 商品属性模板 + 上架属性            # ← 线上实时（新）
3. 上架属性 + property_map.json       # 本地映射表（兜底）
4. 品牌 + 品牌属性pid                 # 老兜底
```

**模板在哪儿拉**：`build_draft_from_task_params` 里、`cat_id`/`gid`/`commit_id` 都就绪之后：

```python
if client and cat_id and gid and commit_id and not task.get("商品属性模板"):
    try:
        task["商品属性模板"] = fetch_template(client, cat_id=cat_id,
                                              goods_commit_id=commit_id, goods_id=gid)
    except Exception:
        task["商品属性模板"] = {}     # 拉不到就走兜底，不阻断发布
```

---

## 5. 限流：最容易踩的坑

### 5.1 症状

```json
{
  "error_code": 54001,
  "error_msg": "操作太过频繁，请稍后再试！",
  "result": {"verifyAuthToken": "RX7_VPwv60xXk0pnsGWOKwe8db11c09a5c977ee"}
}
```

**注意 `result` 是个 dict 而不是数组。**

如果不检查 `error_code`，代码会把「result 是 dict」误判成「老结构」，静默返回空列表，表现为**「一级类目返回空」**，排查很久才发现是被风控了。

### 5.2 处理

代码里 `_check()` 会明确抛出：

```
类目接口被限流（54001 操作太过频繁，请稍后再试！）：
隔几分钟再跑，或者调大 pdd/client.py 的请求间隔
```

**实测**：连续试了几个路径后 10 分钟内一直锁着，冷却时间不短。

### 5.3 缓解手段

| 手段 | 效果 |
|---|---|
| 请求间隔 3~5 秒随机（`client.py` 默认） | 基础防护 |
| 进程内缓存类目树 | 同类目只拉一次 |
| 撞到 54001 就退避几分钟 | 别硬刚 |
| `PDD_REQUEST_DELAY_MIN_MS` / `MAX_MS` 调大 | 批量跑批时建议 5000~8000 |

**注意**：`cat1List` 这类读接口**也需要** `anti-content`，缺了直接 54001。

---

## 6. 已废弃 / 降级

| 文件 | 状态 | 说明 |
|---|---|---|
| `pdd/data/category_map.json` | 降级兜底 | 只在线上接口不可用时用 |
| `pdd/data/property_map.json` | 降级兜底 | 同上 |
| `pdd/data/pdd_cat_name_ids.json` | 历史产物 | 从商品列表反推的结果，供参考 |
| `pdd/category.py::resolve()` | 保留兼容 | 新代码用 `category_online.resolve_online()` |

**不要**再往这几张表里手工加数据 —— 加了也不会走，主路径是接口。

---

## 7. 待办

1. **属性联动未接线**：`sub-property` 能调通，多级属性的递归补齐没写
2. **选项分页未处理**：`values.total > len(content)` 时要带分页参数再拉（实测当前类目都是全给）
3. **限流节奏没摸清**：什么频率安全、冷却多久，需要实测记录
4. **全量批量跑批**：900+ 商品目前串行，无失败重试和断点续跑
5. **`property_map.json` 该清理掉**：已降级但没删，容易误用

---

## 8. 快速自检

```powershell
cd C:\Users\A\work\waai_automation

# 类目接口通不通（会真实请求一次）
python -c "from pdd.client import PddClient; from pdd.category_online import list_level1; print(len(list_level1(PddClient())))"

# 解析一个完整路径
python -c "
from pdd.client import PddClient
from pdd.category_online import resolve_online
c = PddClient(); c.load_session()
print(resolve_online(c, full_path='婴童尿裤>布尿裤/尿垫>布尿裤'))
"
```

**如果报 54001，等几分钟再来。**
