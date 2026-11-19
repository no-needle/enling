# 词根 Demand API Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (inline; user said 开工). Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把词根需求归类/词根分析接口落成可调用的 `BianjieClient` 方法 + AES 解密 + CLI `demand`。

**Architecture:** `api_base` 登录；`plugs_base` 打 demand；`demand.py` 封装路径与参数；成功响应对 `data` 做 `decrypt_by_aes`。

**Tech Stack:** Python 3、requests、cryptography、pytest、responses

## Global Constraints

- 沟通与注释：简体中文讲解型注释（AGENTS.md）
- 凭据不进仓库；CLI 不打印完整 JWT
- 协议字段对齐前端；POST 业务用 JSON
- 不强制外网 E2E；单测 mock `biplugs`
- 用户未要求则不 git commit

---

### Task 1: `decrypt_by_aes`

**Files:**
- Modify: `bianjie/crypto.py`
- Test: `tests/test_crypto.py`

**Interfaces:**
- Produces: `decrypt_by_aes(cipher_b64: str) -> str`

- [x] **Step 1:** 写失败测试：`encrypt_password` 后再 `decrypt_by_aes` 还原明文
- [x] **Step 2:** `pytest tests/test_crypto.py::test_decrypt_by_aes_roundtrip -v` 期望 FAIL
- [x] **Step 3:** 实现 `decrypt_by_aes`（AES-128-ECB PKCS7，同 `AES_KEY`）
- [x] **Step 4:** 测试 PASS

---

### Task 2: `demand.py` + `BianjieClient.plugs_base`

**Files:**
- Create: `bianjie/demand.py`
- Modify: `bianjie/client.py`
- Modify: `bianjie/__init__.py`
- Test: `tests/test_demand.py`

**Interfaces:**
- Produces:
  - `DemandApiError`
  - `BianjieClient(plugs_base=...)`
  - `root_key_list` / `root_key_list_by_dy` / `root_key_list_auto`
  - `get_keyword_by_root` / `get_dy_keyword_by_root`
  - `get_goods_info_by_root` / `get_dy_goods_info_by_dy_root`
  - `get_goods_info_by_keyword` / `get_dy_goods_list_by_keyword`
  - `get_pin_picture`
- Consumes: `decrypt_by_aes`；`client.get/post` 支持相对 path + `base_url=plugs_base`

- [x] **Step 1:** 写 `test_root_key_list_get_decrypts`（mock biplugs GET，密文 data）
- [x] **Step 2:** 写 `test_get_keyword_by_root_posts_json`（断言 JSON Content-Type + body）
- [x] **Step 3:** 跑测 FAIL
- [x] **Step 4:** 实现 demand 模块与 client 委托；`get/post` 增加可选 `base_url`
- [x] **Step 5:** 补齐其余方法的单测至少覆盖 TX GET 商品 csv 与 DY POST keywords
- [x] **Step 6:** `pytest tests/test_demand.py tests/test_crypto.py -v` PASS

---

### Task 3: CLI `demand` + 文档

**Files:**
- Modify: `bianjie/cli.py`
- Modify: `README.md`
- Modify: `.env.example`
- Modify: `AGENTS.md`（库说明如有新增）

- [x] **Step 1:** 增加 `demand` 子命令：`root-list` / `keywords` / `goods-by-root` / `goods-by-keyword` / `pin`
- [x] **Step 2:** `_build_client_from_env` 读 `BIANJIE_PLUGS_BASE`
- [x] **Step 3:** README / `.env.example` 补充用法
- [x] **Step 4:** `python -m bianjie demand --help` 可用；全量 pytest PASS

---

## Spec coverage

| Spec | Task |
|------|------|
| decrypt_by_aes | 1 |
| plugs_base + 9 APIs + DemandApiError | 2 |
| CLI + README + BIANJIE_PLUGS_BASE | 3 |
