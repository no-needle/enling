"""抖店官方发布页的单次表单操作。复用当前店铺标签，仅监听页面提交的回执。
选择器取自影刀 selectorsV2.xml 的流程 7、14～26、29、31，遇到验证或字段歧义即停止。
"""
import json  # 解析浏览器返回的 HTTP 响应，业务错误也可能返回 200。
import re  # 按完整可见文本匹配按钮和规格，避免 1 包匹配 11 包。
from decimal import Decimal  # 十进制比较避免价格浮点误差。
from pathlib import Path  # 将任务传入的本机文件名恢复为尺寸检查所需的路径对象。
from urllib.parse import urlsplit  # 只认官方网站的商品新建响应。

from common.taskhub.lease import ensure_lease
from ..browser.shop_switch import read_current_shop_name
from .anti_risk import looks_like_publish_risk_text
from .feishu.product import validate_main_image_aspects
from .risk import DEFAULT_CREATE_URL


def _channel_refused(raw):
    """必须收到明确的通道拒绝。网络、验证、商品校验和结果不明都不重复提交。"""
    try:
        packet = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(packet, dict) or packet.get("error") or str(packet.get("status")) != "200":
            return False
        body = json.loads(packet["text"])
        if not isinstance(body, dict) or str(body.get("code")) != "10013":
            return False
        msg = str(body.get("msg") or "")
        return (body.get("data") in (None, {}) and not body.get("product_id")
                and looks_like_publish_risk_text(msg)
                and not re.search("验证|验证码|封禁|限制发布|禁止发布|暂停发布|无权限|登录|频繁|超时|已提交|已创建", msg))
    except (KeyError, ValueError, TypeError):
        return False


def _exact(text):
    return re.compile(r"^\s*" + re.escape(str(text)) + r"\s*$")


def _guard(page, shop):
    ensure_lease()
    # 标题输入框可能比顶栏先渲染。连续两次完整匹配才继续，避免切店时误认旧页面。
    target = (shop or "").strip()
    matched = False
    for attempt in range(9):
        if attempt:
            page.wait_for_timeout(250)
        current = (read_current_shop_name(page) or "").strip()
        if target and current == target:
            if matched:
                break
            matched = True
        else:
            matched = False
    else:
        raise ValueError(f"网页店铺与任务不符或无法确认，任务店铺={target or '空'}，网页店铺={current[:80] or '未读取到'}")
    if page.locator('iframe[src*="captcha"]:visible, [id*="captcha"]:visible').count():
        raise ValueError("网页要求人工验证")


def _upload(page, area, selector, label, paths, *, offset=0):
    """逐张确认同一区域新增预览，避免文件选择器关闭后立即覆盖前一张图。"""
    if not paths:
        return
    root = page.locator(area)
    # 仅统计素材缩略图，过滤上传按钮及说明图标。新版页面也可能用背景图展示预览。
    previews = root.locator('ul img[src]:visible, ul [style*="background-image"]:visible')
    for index, path in enumerate(paths, offset):
        controls = root.locator(selector)
        if label:
            controls = controls.filter(has_text=_exact(label))
        # 影刀 XML 的第二张、第三张对应不同槽位，部分版本只保留一个追加按钮。
        controls.first.wait_for(timeout=10000)
        count = controls.count()
        target = controls.nth(index) if count > 1 and not label else controls.first
        before = previews.count()
        if before != index:
            raise ValueError("网页已有素材数量与预期不符，请核对默认图片")
        with page.expect_file_chooser(timeout=12000) as event:
            target.click(timeout=10000)
        event.value.set_files(str(path))
        previews.nth(before).wait_for(timeout=60000)
        root.locator(".ecom-g-upload-list-item-uploading:visible").first.wait_for(state="hidden", timeout=60000)
        if previews.count() != before + 1 or root.locator(".ecom-g-upload-list-item-error:visible").count():
            raise ValueError("网页图片数量异常或上传失败")


def _field(page, label, values):
    if not values:
        return
    box = page.locator(f'[attr-field-id={json.dumps(label, ensure_ascii=False)}]:visible')
    if not box.count() and label == "导购短标题":
        box = page.locator('input[dropdownclassname="auto-dropdown-id-导购短标题"]:visible')
        if box.count():
            box.fill(values[0], timeout=5000)
            return True
    if not box.count() and label == "运费模板":
        box = page.get_by_text(label, exact=True).locator(
            'xpath=ancestor::div[.//div[contains(@class,"ecom-g-select-selector")]][1]'
        )
    if not box.count():
        return False
    dropdown = box.locator(".ecom-g-select-selector:visible")
    if dropdown.count():
        for value in values:
            if box.get_by_text(value, exact=True).count():
                continue
            dropdown.click(timeout=5000)
            search = box.locator('input[type="search"]:visible:not([readonly])')
            if search.count():
                search.fill(value, timeout=5000)
            page.locator(".ecom-g-select-item-option:visible").filter(has_text=_exact(value)).click(timeout=6000)
            page.keyboard.press("Escape")
    else:
        box.locator("input:visible").fill("，".join(values), timeout=5000)
    return True


def _fill_skus(page, form):
    # 影刀流程 31 的表格可能按平台推荐顺序重排，价格、库存、编码必须按名称绑定。
    rows = page.locator("tr.ecom-g-table-row.row-vertical-top:visible")
    manual = page.get_by_text("切换手动填写", exact=True)
    if manual.is_visible():
        manual.click()
    groups = form["groups"]
    if not groups or any(len(g["spec_values"]) != 1 for g in groups[1:]):
        raise ValueError("网页无法唯一绑定多维规格与价格行")
    # 同一任务中第一组对应价格行，后续组为所有 SKU 共享的均码或包装规格。
    for group in groups:
        name = group["name"]
        if not page.get_by_text(name, exact=True).first.is_visible():
            page.get_by_role("button", name="添加规格类型").click(timeout=6000)
            page.get_by_text(name, exact=True).last.click(timeout=6000)
        for spec in group["spec_values"]:
            value = spec["name"]
            if rows.filter(has=page.get_by_text(value, exact=True)).count():
                continue
            entries = page.locator('[class*="cascader-picker-show-search"]:visible input:visible')
            if len(groups) > 1:
                # 多组表单禁止盲用最后一个输入框，以免把套餐名填进尺码。
                section = page.get_by_text(name, exact=True).locator(
                    'xpath=ancestor::div[.//*[contains(@class,"cascader-picker-show-search")]][1]'
                )
                entries = section.locator('[class*="cascader-picker-show-search"]:visible input:visible')
            entry = entries.last
            entry.fill(value, timeout=6000)
            option = page.locator(".ecom-g-cascader-menu-item:visible").filter(has_text=_exact(value))
            if spec.get("measure_info"):
                # 计量规格只能选择平台识别的完整标准值，不把单位串降为自定义文本。
                option.click(timeout=6000)
            elif option.count():
                option.click()
            else:
                entry.press("Enter")
    for group in groups:
        for spec in group["spec_values"]:
            rows.filter(has=page.get_by_text(spec["name"], exact=True)).first.wait_for(timeout=8000)
    if rows.count() != len(form["skus"]):
        raise ValueError("网页规格行与任务数量不一致")
    if any(s.get("_spec_path") for s in form["skus"]):
        switch = page.locator('[class*="specPic"] button[role="switch"][aria-checked="false"]:visible')
        if switch.count():
            switch.click(timeout=5000)
    for sku in form["skus"]:
        row = rows.filter(has=page.get_by_text(sku["name"], exact=True))
        if sku.get("_spec_path"):
            # 影刀流程 41 的图片入口在规格输入框的下一个兄弟节点，旧版表单则放在价格行内。
            groups = page.locator('[class*="skuValue"] span.ecom-g-input-group:visible')
            matches = [group for group in groups.all() if sku["name"] in
                       group.locator("input").evaluate_all("nodes => nodes.map(node => node.value)")]
            if len(matches) > 1:
                raise ValueError("同名规格图位置不唯一")
            source = matches[0] if matches else page.locator(
                '[class*="cascader-picker-show-search"]:visible'
            ).filter(has_text=_exact(sku["name"]))
            upload = source.locator("xpath=following-sibling::*[1]")
            if not upload.count():
                upload = row.locator('label:visible, [class*="specPic"] button:visible')
            with page.expect_file_chooser(timeout=10000) as event:
                upload.click(timeout=7000)
            event.value.set_files(sku["_spec_path"])
        # XML 中价格、库存共用数字输入框，按列名取值，避免表格增加列后把价格写成库存。
        for column, key in (("price", "price"), ("stock_info", "stock"), ("code", "code")):
            field = row.locator(f'td.attr-column-field_{column} input:visible')
            field.fill(str(sku[key]), timeout=5000)
            field.blur()
            actual = field.input_value()
            if actual != str(sku[key]):
                # 网页可能把 19.9 格式化成 19.90，编码仍需逐字相等。
                if key == "code" or Decimal(actual) != Decimal(str(sku[key])):
                    raise ValueError(f"网页规格「{sku['name']}」的{column}回读不一致")


def _submit_page(page, shop, receipt, form=None):
    # 先独占回执再点击。断网或未收到商品 ID 时保留占位，避免下次重跑重复发布。
    def created(response):
        url = urlsplit(response.url)
        return (url.scheme == "https" and url.hostname == "fxg.jinritemai.com"
                and url.path == "/product/tproduct/addWithSchema" and response.request.method == "POST")

    submit = page.get_by_role("button", name="发布商品", exact=True)
    submit.click(trial=True, timeout=15000)
    _guard(page, shop)
    receipt.parent.mkdir(parents=True, exist_ok=True)
    with receipt.open("x", encoding="ascii") as out:
        out.write("browser-pending")
    # 只有确定尚未执行点击才能撤销本机占位。点击超时可能已经送达，必须保留回执。
    clicked = False
    try:
        with page.expect_response(created, timeout=45000) as event:
            if form is not None:
                form["reserving"] = True
                form["reserve"]()
                form["reserved"] = True
            _guard(page, shop)
            clicked = True
            submit.click(timeout=10000)
    except Exception:
        if (not clicked and not (form or {}).get("reserved")
                and receipt.read_text(encoding="ascii") == "browser-pending"):
            receipt.unlink()
        raise
    response = event.value
    body = response.json()
    pid = str((body.get("data") or {}).get("product_id") or "")
    if (response.status != 200 or str(body.get("code")) != "0" or str(body.get("st", 0)) != "0"
            or str(body.get("errno", 0)) != "0" or not pid.isdecimal() or int(pid) <= 0):
        raise ValueError("网页未确认创建商品，请先在店铺核对，勿重复发布")
    return pid


def _publish_page(page, shop, receipt, form):
    errors = validate_main_image_aspects(pc_paths=[], phone_paths=[], white_paths=[Path(p) for p in form["white"]])
    if errors:
        raise ValueError("；".join(errors))
    if not form["freight"] or not form["pc"]:
        raise ValueError("网页需要人工核对运费模板及首图")
    page.goto(DEFAULT_CREATE_URL, wait_until="domcontentloaded", timeout=30000)
    page.locator("#pg-title-input").wait_for(timeout=20000)
    _guard(page, shop)
    _upload(page, '[attr-field-id="主图"]:visible', "ul label:visible", "图片", form["pc"][:1])
    page.locator("#pg-title-input").fill(form["title"])
    page.locator("#pg-title-input").blur()
    names = [form["category"].get(k + "_cname") for k in ("first", "second", "third", "fourth")]
    if not any(names):
        raise ValueError("当前类目缺少完整名称")
    path = re.compile(r"^\s*" + r"\s*[>/＞]\s*".join(re.escape(s) for s in names if s) + r"\s*$")
    choice = page.get_by_text(path)
    more = page.get_by_text("更多推荐", exact=True)
    if more.is_visible() and not choice.count():
        more.click()
    choice.click(timeout=15000)
    for key in ("品牌", "产品名称"):
        _field(page, key, form["properties"].get(key))
    page.get_by_role("button", name=re.compile("^(确认信息，继续生成|下一步)$")).click(timeout=12000)
    page.get_by_role("button", name="发布商品", exact=True).wait_for(timeout=45000)
    _guard(page, shop)
    page.locator("#pg-title-input").fill(form["title"])
    if form["short"] and not _field(page, "导购短标题", [form["short"]]):
        raise ValueError("未找到网页导购短标题")
    for label, values in form["properties"].items():
        if values and not _field(page, label, values):
            raise ValueError(f"网页无法核对属性「{label}」")
    main = '[attr-field-id="主图"]:visible'
    # 新版页面从首步继承主图，必须先看到首张预览再追加。
    page.locator(main).locator('ul img[src]:visible, ul [style*="background-image"]:visible').first.wait_for(timeout=15000)
    _upload(page, main, 'ul label[class*="button"]:visible', None, form["pc"][1:], offset=1)
    _upload(page, '[attr-field-id="主图3:4"]:visible', "ul label:visible", "上传辅助图", form["phone"])
    _upload(page, '[attr-field-id="白底图"]:visible', "ul label:visible", "上传白底图", form["white"])
    _upload(page, '[attr-field-id="商品详情"]:visible', "ul div.ecom-g-btn:visible", "上传图片", form["detail"])
    _fill_skus(page, form)
    if form["size_required"]:
        # 复用本轮准备好的尺码模板。只选对应编号，不能默认使用列表第一项。
        tid = form["size_id"]
        if not tid or not str(tid).isdigit():
            raise ValueError("缺少可核对的尺码模板编号")
        size = page.locator('[attr-field-id="尺码表"]:visible')
        size.locator(".ecom-g-select-selector:visible").click(timeout=6000)
        page.locator(f'.ecom-g-select-item-option[data-value="{tid}"]:visible').click(timeout=6000)
    reduction = {"1": "下单减库存", "2": "付款减库存"}[str(form["reduce_type"])]
    for text in ("现货", f'{int(form["days"]) * 24}小时', reduction):
        page.get_by_text(text, exact=True).click(timeout=6000)
    if not _field(page, "运费模板", [form["freight"]]):
        raise ValueError("未找到网页运费模板")
    # 文件选择框返回只代表本机文件已选。上传尚未结束或页面标出失败时不能点击发布。
    page.locator(".ecom-g-upload-list-item-uploading:visible").first.wait_for(state="hidden", timeout=60000)
    if page.locator(".ecom-g-upload-list-item-error:visible").count() or page.get_by_text("上传失败", exact=True).count():
        raise ValueError("网页素材上传失败，请检查素材")
    return _submit_page(page, shop, receipt, form)
