# -*- coding: utf-8 -*-
"""临时：用飞书 prepare 业务参数填天猫打星必填项，再点草稿抓包。

飞书字段 → 表单：
- 链接长标题 → title / shopping_title
- 品牌 → keyProp.p-20000
- 素材主图 → /tmall/uploadImage → mainImagesGroup.images
- 运费模版名 → 已在页默认模板（名称对齐则沿用）
- 产品类型/护翼/场景：飞书未直接给选项值时，按类目取合理默认做联调

价格/数量飞书 prepare 未带：沿用页上测试值 99 / 1。
上架：放入仓库（shelfTime.type=2），避免误上架。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402
from common.feishu.media import FeishuMediaClient  # noqa: E402
from tmall.browser.runtime import launch_tmall_page  # noqa: E402

CAT_ID = "121414004"
PUBLISH_URL = (
    "https://sell.publish.tmall.com/tmall/publish.htm"
    f"?catId={CAT_ID}&fromAICategory=true&fromAIPublish=true&newRouter=1"
)
PREPARE = ROOT / "logs" / "tmall_prepare_result.json"
OUT = ROOT / "logs" / "tmall_draft_feishu_fill.json"
MEDIA_DIR = ROOT / "logs" / "tmall_feishu_media"


def _text(val) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, list) and val:
        first = val[0]
        if isinstance(first, dict):
            return str(first.get("text") or first.get("name") or "").strip()
        return str(first).strip()
    if isinstance(val, dict):
        return str(val.get("text") or val.get("name") or "").strip()
    return str(val).strip()


def _pick_image_attachment(task: dict) -> dict:
    """优先「素材主图」jpg；否则「产品白底图（参考）」里的图片。"""
    for field in ("素材主图", "产品白底图（参考）"):
        for att in task.get(field) or []:
            if not isinstance(att, dict):
                continue
            name = str(att.get("name") or "").lower()
            mime = str(att.get("mimeType") or "").lower()
            token = (
                att.get("attachmentToken")
                or att.get("id")
                or att.get("file_token")
            )
            if not token:
                continue
            if name.endswith((".jpg", ".jpeg", ".png", ".webp")) or mime.startswith(
                "image/"
            ):
                return att
    raise RuntimeError("飞书 task_param 无可用主图附件")


def _attachment_extra_url(att: dict) -> str | None:
    url = str(att.get("url") or "").strip()
    if url:
        return url
    extra = str(att.get("extra") or "").strip()
    token = str(
        att.get("attachmentToken") or att.get("id") or att.get("file_token") or ""
    ).strip()
    if extra and token:
        return (
            "https://open.feishu.cn/open-apis/drive/v1/medias/"
            f"{token}/download?extra={quote(extra, safe='')}"
        )
    return None


def _compress_jpeg_under(src: Path, *, max_bytes: int = 480_000) -> bytes:
    """把主图压到 uploadImage 本地上限（约 500KB）以内。"""
    raw = src.read_bytes()
    if len(raw) <= max_bytes:
        return raw
    try:
        from PIL import Image  # noqa: WPS433
        import io

        img = Image.open(src).convert("RGB")
        # 先缩最长边，再降质量
        for side in (1200, 1000, 800, 600):
            w, h = img.size
            scale = min(1.0, side / max(w, h))
            resized = img.resize(
                (max(1, int(w * scale)), max(1, int(h * scale))),
                Image.Resampling.LANCZOS,
            )
            for quality in (85, 75, 65, 55, 45):
                buf = io.BytesIO()
                resized.save(buf, format="JPEG", quality=quality, optimize=True)
                data = buf.getvalue()
                if len(data) <= max_bytes:
                    out = src.with_name(src.stem + f"_le{max_bytes}.jpg")
                    out.write_bytes(data)
                    print("compressed", src.name, len(raw), "->", out.name, len(data))
                    return data
    except Exception as exc:  # noqa: BLE001
        print("compress_warn", exc)
    # 无 Pillow 时：仍返回原图，让上层报清晰错误
    return raw


def download_main_image(task: dict) -> Path:
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    att = _pick_image_attachment(task)
    token = str(
        att.get("attachmentToken") or att.get("id") or att.get("file_token") or ""
    ).strip()
    name = att.get("name") or "main.jpg"
    dest = MEDIA_DIR / name
    if dest.exists() and dest.stat().st_size > 0:
        print("reuse_media", dest, dest.stat().st_size)
        return dest

    app_id = (os.getenv("FEISHU_APP_ID") or "").strip()
    app_secret = (os.getenv("FEISHU_APP_SECRET") or "").strip()
    if not app_id or not app_secret:
        raise RuntimeError("缺少 FEISHU_APP_ID / FEISHU_APP_SECRET")
    client = FeishuMediaClient(app_id=app_id, app_secret=app_secret)
    # 多维表附件必须带 extra=bitablePerm，否则 medias 常 400
    client.download_file(token, dest, extra_url=_attachment_extra_url(att))
    print("downloaded", dest, dest.stat().st_size)
    return dest


def main() -> int:
    load_envs("tmall")
    prepare = json.loads(PREPARE.read_text(encoding="utf-8"))
    task = prepare.get("task_param") or {}

    title = _text(task.get("链接长标题"))
    short_title = _text(task.get("产品短标题"))
    brand = _text(task.get("品牌")) or "哇爱"
    freight_name = _text(task.get("运费模版"))
    product = _text(task.get("销售产品"))
    cat_path = _text(task.get("完整类目"))

    mapping = {
        "title": title,
        "shopping_title": short_title or title,
        "brand": brand,
        "freight_name": freight_name,
        "product": product,
        "cat_path": cat_path,
        # 飞书未直接给出的必填属性：按产妇卫生巾类目取默认联调值
        "bind_wings": {"value": 21959, "text": "否"},  # 是否有护翼*
        "item_product_type": {"value": 6174474, "text": "产妇卫生巾"},  # 产品类型*
        "item_scene": [{"value": 19544012, "text": "产后护理"}],  # 适用场景*
        "price": 99,
        "quantity": 1,
        "shelfTime": {"type": 2},  # 放入仓库*
        "tmDeliveryTime": {"type": "0", "value": None, "setBySku": False},  # 48小时*
    }
    print("mapping", json.dumps(mapping, ensure_ascii=False, indent=2))

    media_path = download_main_image(task)
    # /tmall/uploadImage 本地上传硬限制约 500KB，飞书 01.jpg 常更大 → 压到限额内
    media_bytes = _compress_jpeg_under(media_path, max_bytes=480_000)
    print("media_upload_bytes", len(media_bytes))

    captured: list[dict] = []
    result: dict = {
        "publish_url": PUBLISH_URL,
        "record_id": "reczz28hfCwYuSDp",
        "mapping": mapping,
        "media_path": str(media_path),
        "media_bytes": len(media_bytes),
    }

    with launch_tmall_page(keep_open=True) as page:

        def on_req(request):
            try:
                url = request.url or ""
                if request.method != "POST":
                    return
                if not any(
                    x in url
                    for x in ("submit.htm", "draftSubmit", "previewDraft", "uploadImage")
                ):
                    return
                post = request.post_data or ""
                parsed = parse_qs(post) if post and "multipart" not in (
                    request.headers.get("content-type") or ""
                ) else {}
                jb = (parsed.get("jsonBody") or [""])[0]
                sample = {}
                if jb:
                    try:
                        body = json.loads(jb)
                        sample = {
                            "title": body.get("title"),
                            "price": body.get("price"),
                            "quantity": body.get("quantity"),
                            "keyProp": body.get("keyProp"),
                            "bindProp": body.get("bindProp"),
                            "itemProp_keys": list((body.get("itemProp") or {}).keys())[:10]
                            if isinstance(body.get("itemProp"), dict)
                            else None,
                            "images_n": len(body.get("images") or [])
                            if isinstance(body.get("images"), list)
                            else None,
                            "mainImagesGroup": body.get("mainImagesGroup"),
                            "shelfTime": body.get("shelfTime"),
                            "tmDeliveryTime": body.get("tmDeliveryTime"),
                        }
                    except Exception:  # noqa: BLE001
                        pass
                captured.append(
                    {
                        "phase": "request",
                        "path": urlparse(url).path,
                        "url": url[:350],
                        "form_keys": sorted(parsed.keys()),
                        "bx-v": request.headers.get("bx-v"),
                        "jsonBody_sample": sample,
                        "jsonBody_len": len(jb),
                    }
                )
                print("REQ", urlparse(url).path, "title=", sample.get("title"), "bx=", request.headers.get("bx-v"))
            except Exception:  # noqa: BLE001
                return

        def on_resp(response):
            try:
                url = response.url or ""
                if not any(
                    x in url for x in ("submit.htm", "draftSubmit", "previewDraft", "uploadImage")
                ):
                    return
                text = ""
                try:
                    text = response.text()
                except Exception:  # noqa: BLE001
                    text = ""
                body = None
                try:
                    body = response.json()
                except Exception:  # noqa: BLE001
                    pass
                models = body.get("models") if isinstance(body, dict) else None
                entry = {
                    "phase": "response",
                    "status": response.status,
                    "path": urlparse(url).path,
                    "url": url[:350],
                    "top_keys": sorted(body.keys())[:30] if isinstance(body, dict) else [],
                    "code": body.get("code") if isinstance(body, dict) else None,
                    "imgURL": body.get("imgURL") if isinstance(body, dict) else None,
                    "globalMessage": (models or {}).get("globalMessage") if models else None,
                    "formError": (models or {}).get("formError") if models else None,
                    "preview": (text or "")[:2000],
                }
                captured.append(entry)
                print(
                    "RESP",
                    entry["path"],
                    entry["status"],
                    "gm=",
                    entry.get("globalMessage"),
                    "fe=",
                    json.dumps(entry.get("formError"), ensure_ascii=False)[:200]
                    if entry.get("formError")
                    else None,
                    "img=",
                    entry.get("imgURL") or entry.get("code"),
                )
            except Exception:  # noqa: BLE001
                return

        page.on("request", on_req)
        page.on("response", on_resp)

        try:
            page.goto(PUBLISH_URL, wait_until="load", timeout=60_000)
            page.wait_for_timeout(2500)

            # 1) 上传飞书主图：优先 stream-upload（可 >500KB）；失败再压图走 /tmall/uploadImage
            img_url = ""
            up_body: dict = {}
            su = (
                "https://stream-upload.taobao.com/api/upload.api"
                "?_input_charset=utf-8&appkey=tu&autoCompress=false&compress=false"
                "&folderId=0&picCompress=true&watermark=false"
            )
            up = page.context.request.post(
                su,
                multipart={
                    "file": {
                        "name": media_path.name,
                        "mimeType": "image/jpeg",
                        "buffer": media_path.read_bytes(),
                    }
                },
                headers={"referer": page.url},
            )
            try:
                up_body = up.json()
            except Exception:  # noqa: BLE001
                up_body = {"_text": (up.text() or "")[:300]}
            result["upload_stream"] = {"status": up.status, "body": up_body}
            print("upload_stream", up.status, up_body)
            if isinstance(up_body, dict) and up_body.get("success"):
                obj = up_body.get("object") or {}
                img_url = str(obj.get("url") or "")
                if img_url.startswith("//"):
                    img_url = "https:" + img_url

            if not img_url:
                token = page.evaluate(
                    """() => {
                      const m = document.cookie.match(/(?:^|; )_tb_token_=([^;]+)/);
                      return m ? decodeURIComponent(m[1]) : '';
                    }"""
                )
                up2 = page.context.request.post(
                    f"https://sell.publish.tmall.com/tmall/uploadImage?_tb_token_={token}",
                    multipart={
                        "itemImage": {
                            "name": media_path.stem + ".jpg",
                            "mimeType": "image/jpeg",
                            "buffer": media_bytes,
                        },
                        "_tb_token_": token,
                    },
                    headers={
                        "x-requested-with": "XMLHttpRequest",
                        "referer": page.url,
                        "accept": "application/json",
                    },
                )
                try:
                    up_body = up2.json()
                except Exception:  # noqa: BLE001
                    up_body = {"_text": (up2.text() or "")[:300]}
                result["upload_local"] = {"status": up2.status, "body": up_body}
                print("upload_local", up2.status, up_body)
                if isinstance(up_body, dict):
                    img_url = str(up_body.get("imgURL") or "")
                    if img_url.startswith("//"):
                        img_url = "https:" + img_url
                if not img_url or str(up_body.get("code")) not in ("0", "0.0"):
                    raise RuntimeError(f"主图上传失败: {up_body}")

            # 2) 写必填到 engine formValues + 组件
            filled = page.evaluate(
                """({mapping, imgUrl, imgMeta}) => {
                  const eng = window.__SELL_STATE__.engine || window.GlobalStore.engine;
                  const models = eng.getModels();
                  const fv = models.formValues || {};
                  const img = {
                    url: imgUrl,
                    pix: imgMeta.pix || '',
                    size: imgMeta.size || 0,
                    name: imgMeta.name || 'main.jpg',
                  };

                  fv.title = mapping.title;
                  fv.shopping_title = {title: mapping.shopping_title || mapping.title};
                  fv.price = mapping.price;
                  fv.quantity = mapping.quantity;
                  fv.keyProp = Object.assign({}, fv.keyProp || {}, {
                    'p-20000': {value: 129665155, text: mapping.brand || '哇爱'},
                  });
                  fv.bindProp = Object.assign({}, fv.bindProp || {}, {
                    'p-1951808': mapping.bind_wings,
                  });
                  fv.itemProp = Object.assign({}, fv.itemProp || {}, {
                    'p-576146739': mapping.item_product_type,
                    'p-576148035': mapping.item_scene,
                  });
                  fv.images = [img];
                  fv.mainImagesGroup = {images: [img]};
                  fv.productConfirm = [{value: '1'}];
                  fv.shelfTime = Object.assign({}, fv.shelfTime || {}, mapping.shelfTime, {
                    serverTime: (fv.shelfTime && fv.shelfTime.serverTime) || Date.now(),
                  });
                  fv.tmDeliveryTime = mapping.tmDeliveryTime;
                  // 提取方式/运费：保留页默认（买家承担 + 模板），与飞书运费模版名对齐即可
                  if (!fv.tmExtractWay) {
                    fv.tmExtractWay = {
                      etc: null,
                      logistics: {value: '1', buyer: {value: '1', template: {value: '52799572370'}}},
                      value: ['2'],
                    };
                  }

                  eng.updateModels({formValues: fv, formError: {}});

                  const setVal = (name, value) => {
                    const c = eng.getComponent(name);
                    if (!c) return 'missing';
                    try {
                      c.setProps(Object.assign({}, c.getProps() || {}, {value}));
                      if (c.emit) c.emit('change', value);
                      return 'ok';
                    } catch (e) {
                      return String(e);
                    }
                  };

                  const comps = {
                    title: setVal('title', mapping.title),
                    shopping_title: setVal('shopping_title', {title: mapping.shopping_title || mapping.title}),
                    price: setVal('price', mapping.price),
                    quantity: setVal('quantity', mapping.quantity),
                    keyProp: setVal('keyProp', fv.keyProp),
                    bindProp: setVal('bindProp', fv.bindProp),
                    itemProp: setVal('itemProp', fv.itemProp),
                    mainImagesGroup: setVal('mainImagesGroup', {images: [img]}),
                    images: setVal('images', [img]),
                    productConfirm: setVal('productConfirm', [{value: '1'}]),
                    shelfTime: setVal('shelfTime', fv.shelfTime),
                    tmDeliveryTime: setVal('tmDeliveryTime', fv.tmDeliveryTime),
                    tmExtractWay: setVal('tmExtractWay', fv.tmExtractWay),
                  };

                  // 读运费模板文案，核对飞书名
                  let freightText = null;
                  try {
                    const tw = fv.tmExtractWay;
                    freightText = tw && tw.logistics && tw.logistics.buyer && tw.logistics.buyer.template;
                  } catch (e) {}

                  const after = eng.getModels().formValues || {};
                  return {
                    comps,
                    title: after.title,
                    price: after.price,
                    quantity: after.quantity,
                    keyProp: after.keyProp,
                    bindProp: after.bindProp,
                    itemProp: {
                      'p-576146739': after.itemProp && after.itemProp['p-576146739'],
                      'p-576148035': after.itemProp && after.itemProp['p-576148035'],
                    },
                    images_n: (after.images || []).length,
                    mainImagesGroup: after.mainImagesGroup,
                    shelfTime: after.shelfTime,
                    tmDeliveryTime: after.tmDeliveryTime,
                    freightTemplate: freightText,
                    pageFreightNameHint: mapping.freight_name,
                  };
                }""",
                {
                    "mapping": mapping,
                    "imgUrl": img_url,
                    "imgMeta": {
                        "name": media_path.name,
                        "size": len(media_bytes),
                        "pix": "1200x1200",
                    },
                },
            )
            result["filled"] = filled
            print("filled", json.dumps(filled, ensure_ascii=False)[:900])

            # 3) 点草稿（放入仓库，不正式上架）
            page.evaluate(
                """() => {
                  for (const hit of Array.from(document.querySelectorAll('button')).filter(
                    b => /保存草稿|草稿保存/.test(b.innerText || '')
                  )) {
                    hit.classList.remove('hidden');
                    hit.style.cssText =
                      'display:inline-block!important;visibility:visible!important;opacity:1!important;position:fixed;left:20px;bottom:80px;z-index:99999';
                    hit.removeAttribute('disabled');
                    hit.click();
                  }
                }"""
            )

            snapshots = []
            for i in range(45):
                page.wait_for_timeout(400)
                if any(
                    c.get("phase") == "response"
                    and "submit.htm" in (c.get("url") or "")
                    for c in captured
                ):
                    page.wait_for_timeout(1200)
                    break
                if i in (6, 15, 28):
                    err = page.evaluate(
                        """() => {
                          const eng = window.__SELL_STATE__.engine || window.GlobalStore.engine;
                          const fe = (eng.getModels() || {}).formError || {};
                          const msgs = [];
                          const walk = (o, p) => {
                            if (!o || typeof o !== 'object') return;
                            if (Array.isArray(o.message) && o.message.length) {
                              msgs.push({path: p, message: o.message});
                            }
                            for (const [k, v] of Object.entries(o)) {
                              if (v && typeof v === 'object') walk(v, p ? p + '.' + k : k);
                            }
                          };
                          walk(fe, '');
                          return {
                            formErrorMsgs: msgs.slice(0, 30),
                            title: (eng.getModels().formValues || {}).title,
                          };
                        }"""
                    )
                    snapshots.append({"i": i, **err})
                    print("snap", i, json.dumps(err, ensure_ascii=False)[:500])
            result["snapshots"] = snapshots

        except Exception as exc:  # noqa: BLE001
            result["error"] = str(exc)
            print("error", exc)
        finally:
            result["captured"] = captured
            OUT.write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print("captured", len(captured), "wrote", OUT)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
