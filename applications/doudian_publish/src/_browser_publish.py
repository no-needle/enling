"""抖店官方发布页的单次表单操作。复用当前店铺标签，仅监听页面提交的回执。
选择器取自影刀 selectorsV2.xml 的流程 7、14～26、29、31、56，遇到验证或字段歧义即停止。
"""
import json  # 解析浏览器返回的 HTTP 响应，业务错误也可能返回 200。
import re  # 按完整可见文本匹配按钮和规格，避免 1 包匹配 11 包。
from contextlib import contextmanager  # 把连续的浏览器动作归入同一日志步骤。
from time import monotonic  # 用单调时钟统计耗时，避免系统校时影响结果。
from decimal import Decimal  # 十进制比较避免价格浮点误差。
from pathlib import Path  # 将任务传入的本机文件名恢复为尺寸检查所需的路径对象。
from urllib.parse import urlsplit  # 只认官方网站的商品新建响应。

from taskhub_core.runlog import get_logger  # 复用任务日志记录网页执行阶段，不输出页面或会话内容。
from taskhub_gateway.lease import LeaseLost, ensure_lease
from doudian.browser.shop_switch import read_current_shop_name
from doudian.publish.anti_risk import looks_like_publish_risk_text
from .feishu_product import validate_main_image_aspects
from doudian.publish.risk import DEFAULT_CREATE_URL


# 写入和终检共用表格列、规格图及业务控件定位规则。
from ._web_validation import (
    _validate_form, _box, _toggle, _service, _weight, _previews,
    _size_chart, _certificate, _ROW_INFO, _picture_token,
)


def _platform_prohibition(msg):
    """平台明确禁止模拟发品时，不能把它当成可换通道重试的普通拒绝。"""
    return "严禁使用非正规技术手段模拟发品" in msg or "禁止模拟发品" in msg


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
                and not _platform_prohibition(msg) and looks_like_publish_risk_text(msg)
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


# 新版编辑页把商详缩略图放在独立的拖拽列表。只匹配列表项，排除高级编辑器和帮助图标。
_DETAIL_AREA = '[attr-field-id="商品详情"]:visible'
_DETAIL_ITEM = '[class*="previewInstanceImgSortableList"] [class*="previewInstanceImgSortableItem"]:visible'


def _first_detail(page):
    """只在前后两步的预览来源相同且唯一时复用首图，地址只在本次进程内比较。"""
    images = page.locator(_DETAIL_AREA).locator('ul img[src]:visible,'+_DETAIL_ITEM+' img[src]:visible')
    if images.count()==1:
        return images.get_attribute("src")
    return None


def _upload_new_details(page, paths, inherited=None):
    """仅在本次新建商品的空白流程中替换平台预填图，已有商品编辑不使用此入口。"""
    if not paths:
        return
    items = page.locator(_DETAIL_AREA).locator(_DETAIL_ITEM)
    if inherited and _first_detail(page)==inherited:
        _upload(page, _DETAIL_AREA, "ul div.ecom-g-btn:visible", "上传图片", paths[1:], offset=1)
        return
    # 平台可能已将主图自动填入商详。逐次确认数量减少，避免异步重绘时误删或重复点击。
    for count in range(items.count(), 0, -1):
        with _stage(f"清理新建表单预填详情图，剩余 {count} 张"):
            ensure_lease()
            items.last.hover(timeout=5000)
            items.last.locator('[class*="iconDelete"]:visible').click(timeout=5000)
            items.nth(count - 1).wait_for(state="hidden", timeout=10000)
            if items.count() != count - 1:
                raise ValueError("预填详情图数量发生变化，请核对页面")
    _upload(page, _DETAIL_AREA, "ul div.ecom-g-btn:visible", "上传图片", paths)


def _upload(page, area, selector, label, paths, *, offset=0):
    """逐张确认同一区域新增预览，避免文件选择器关闭后立即覆盖前一张图。"""
    if not paths:
        return
    root = page.locator(area)
    # 仅统计素材缩略图，过滤上传按钮及说明图标。新版页面也可能用背景图展示预览。
    previews = root.locator('ul img[src]:visible, ul [style*="background-image"]:visible')
    if area == _DETAIL_AREA:
        # 空列表可能在首图上传后才挂载，使用动态联合定位器同时支持旧版 ul。
        previews = previews.or_(root.locator(_DETAIL_ITEM).filter(has=page.locator("img[src]")))
    for index, path in enumerate(paths, offset):
        controls = root.locator(selector)
        if label:
            controls = controls.filter(has_text=_exact(label))
        if area==_DETAIL_AREA and not controls.count():
            buttons = root.locator('button:visible').filter(has_text=_exact("上传图片"))
            if buttons.count()==1:
                controls = buttons
        # 实测已上传位置会从 label 变为 img。每次取最左侧空位，不能再用图片总序号索引剩余按钮。
        action = "等待上传入口"
        target = controls.first
        region = area.split('"')[1] if '"' in area else area
        with _stage(f"{region} 第 {index + 1}/{offset + len(paths)} 张"):
            initial, available = previews.count(), controls.count()
            try:
                target.wait_for(timeout=10000)
                before = initial
                if before != index:
                    raise ValueError("网页已有素材数量与预期不符，请核对默认图片")
                action = "点击空位并打开文件选择器"
                with page.expect_file_chooser(timeout=12000) as event:
                    target.click(timeout=10000)
                action = "选择素材文件"
                event.value.set_files(str(path))
                action = "等待新增预览"
                previews.nth(before).wait_for(timeout=60000)
                action = "等待上传完成"
                root.locator(".ecom-g-upload-list-item-uploading:visible").first.wait_for(state="hidden", timeout=60000)
                if previews.count() != before + 1 or root.locator(".ecom-g-upload-list-item-error:visible").count():
                    raise ValueError("网页图片数量异常或上传失败")
            except Exception as exc:
                if type(exc).__name__ != "TimeoutError":
                    raise
                raise ValueError(f"{action}超时，操作前预览 {initial} 张，可用入口 {available} 个") from exc



def _select_material(page, box, value, label="材质"):
    """影刀流程 29 在材质搜索为空时新建属性。只使用当前控件明确提供的入口。"""
    popup = page.locator(f".ecom-g-select-dropdown.auto-dropdown-id-{label}:visible")
    search = box.locator('input[aria-controls]:visible')
    if search.count() == 1:
        # 下拉层挂在 body，aria-controls 关联到列表，不能误点其他属性的同名选项。
        target = json.dumps(search.get_attribute("aria-controls"))
        popup = popup.or_(page.locator(".ecom-g-select-dropdown:visible").filter(
            has=page.locator(f"[id={target}]")))
    # 影刀流程 29 的树形多选浮层可能挂在 body 下，没有 aria-controls 时只认唯一展开层。
    if not popup.count():
        popup = page.locator('.ecom-g-select-dropdown:visible,[class*="multiSelectDropdown"]:visible')
        if popup.count()>1:
            raise ValueError("无法唯一识别属性选项浮层")
    option = popup.locator('.ecom-g-select-item-option:visible,[class*="select-tree-treenode"]:visible').filter(has_text=_exact(value))
    empty = popup.get_by_text("暂无数据", exact=True).and_(page.locator(":visible"))
    create = popup.locator('[class*="newSKU"]:visible').filter(has_text=re.compile(
        r"^\s*\+\s*新建(?:属性|"+re.escape(label)+r")?\s*$"))
    _step("等待属性搜索结果", lambda: option.or_(empty).or_(create).first.wait_for(timeout=6000))
    if not option.count():
        # 搜索防抖期间可能暂时显示空态，先给标准选项一次刷新机会。
        page.wait_for_timeout(500)
    if option.count():
        _step("选择标准材质", lambda: option.click(timeout=5000))
    else:
        if label=="品牌" or create.count()!=1 or popup.locator('[aria-busy=true]:visible').count():
            raise ValueError("材质没有匹配的标准选项，页面未提供唯一的新建入口")
        _step("打开新建材质", lambda: create.click(timeout=5000))
        editor = popup.locator('[class*="addSKUNameEditWrapper"]:visible')
        if not editor.count():
            editor = popup
        field = editor.locator('input[class*="skuNameInput"]:visible, [class*="inputItem"] input:visible')
        _step("填写新建材质", lambda: field.fill(value, timeout=5000))
        ensure_lease()
        _step("确认新建材质", lambda: editor.locator('img[alt="确认"]:visible').click(timeout=5000))
    # 搜索词留在 input 不代表已经选中，必须回读字段内的已选项。
    selected = box.get_by_text(value, exact=True).and_(page.locator(":visible"))
    _step("回读材质", lambda: selected.first.wait_for(timeout=5000))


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
    # 已选品牌可能只显示静态文字，不能把没有下拉框的已选品牌当作自由输入框。
    if label == "品牌" and box.get_by_text(values[0], exact=True).and_(page.locator(":visible")).count():
        return True
    # 单选、复选框常把原生 input 隐藏，点击对应的可见标签才能触发表单联动。
    choices = box.locator('label:visible').filter(has=page.locator('input[type="radio"],input[type="checkbox"]'))
    if choices.count():
        options = [item.inner_text().strip() for item in choices.all()]
        if any(options.count(value) != 1 for value in values):
            raise ValueError(f"属性「{label}」选项缺失或不唯一")
        for item in choices.all():
            ctrl = item.locator('input[type="checkbox"],input[type="radio"]')
            chosen = item.inner_text().strip() in values
            if chosen != ctrl.is_checked() and (chosen or ctrl.get_attribute("type") == "checkbox"):
                item.click(timeout=5000)
        return True
    # 新版属性可能只有 ARIA 状态。先核对每个选项的可见名称再点击，禁用项只能读。
    roles = box.locator('[role=radio]:visible,[role=checkbox]:visible')
    if roles.count():
        names = [item.inner_text().strip() for item in roles.all()]
        if any(names.count(value)!=1 for value in values):
            raise ValueError(f"属性「{label}」选项缺失或重复")
        for item in roles.all():
            chosen = item.inner_text().strip() in values
            if chosen or item.get_attribute("role")=="checkbox":
                _toggle(item, chosen, True)
        return True
    native = box.locator("select:visible")
    if native.count():
        native.select_option(label=values, timeout=5000)
        return True
    text = box.locator('textarea:visible,[contenteditable="true"]:visible')
    if text.count():
        text.fill("，".join(values), timeout=5000)
        text.blur()
        return True
    dropdown = box.locator(".ecom-g-select-selector:visible")
    if dropdown.count():
        for value in values:
            if box.get_by_text(value, exact=True).and_(page.locator(":visible")).count():
                continue
            dropdown.click(timeout=5000)
            search = box.locator('input[type="search"]:visible:not([readonly])')
            if search.count():
                search.fill(value, timeout=5000)
            # 影刀对产品名称直接录入。可输入的组合框允许自定义名称，品牌仍必须选中资质选项。
            if label == "产品名称" and search.count():
                search.press("Tab", timeout=5000)
                # 保留旧版自由输入框。带候选列表的搜索框必须选择并回读已选项。
                if box.locator(".ecom-g-select-selection-item:visible").filter(has_text=_exact(value)).count():
                    continue
                if not search.get_attribute("aria-controls") and not search.get_attribute("role") and search.input_value()==value:
                    continue
                dropdown.click(timeout=5000)
                search.fill(value, timeout=5000)
            if label in ("材质", "鞋面材质", "面料材质") or (
                    label!="品牌" and page.locator('.ecom-g-select-dropdown:visible [class*="newSKU"]:visible').count()):
                _select_material(page, box, value, label)
            else:
                page.locator(".ecom-g-select-item-option:visible").filter(has_text=_exact(value)).click(timeout=6000)
            page.keyboard.press("Escape")
    else:
        inputs = box.locator("input:visible")
        if inputs.count()==len(values)>1 and box.locator('input[type=date]:visible').count()==len(values):
            # 日期范围有明确的起止顺序，不能拼接后一起写入首个输入框。
            for field, value in zip(inputs.all(), values, strict=True):
                field.fill(value, timeout=5000)
                field.blur()
        else:
            value = "，".join(values)
            if inputs.count()==1 and inputs.get_attribute("type")=="datetime-local":
                value = value.replace(" ", "T")
            inputs.fill(value, timeout=5000)
            inputs.blur()
    return True


def _fill_freight(page, form):
    """优先使用本店接口确认的模板编号和实际名称，拒绝同名不同编号的选项。"""
    fid = str(form.get("freight_id") or "")
    box = page.locator('[attr-field-id="运费模板"]:visible')
    if box.count() == 1:
        native = box.locator("select:visible")
        if native.count():
            opts = native.locator("option").evaluate_all("os=>os.filter(o=>!o.disabled && o.value).map(o=>[o.value,o.textContent.trim()])")
            matches = [(code, label) for code,label in opts if (code==fid if fid else label==form["freight"])]
            if len(matches)!=1:
                raise ValueError("运费模板未唯一匹配")
            code, label = matches[0]
            if code=="0" or not label or (form.get("freight") and form["freight"]!=label):
                raise ValueError("运费模板编号与名称冲突")
            native.select_option(value=code, timeout=4000)
            form.update(freight=label, freight_id=code)
            return
        trigger = box.locator(".ecom-g-select-selector:visible")
        if trigger.count() == 1:
            trigger.click(timeout=5000)
            options = page.locator(".ecom-g-select-item-option:visible")
            try:
                search = box.locator('input[type=search]:visible:not([readonly])')
                if not fid and search.count()==1:
                    search.fill(form["freight"], timeout=4000)
                options.first.wait_for(timeout=3000)
                if not fid:
                    exact = options.filter(has_text=_exact(form["freight"]))
                    exact.first.wait_for(timeout=5000)
                    if exact.count()!=1:
                        raise ValueError("运费模板重名，请提供编号")
                    form["freight_id"] = exact.get_attribute("data-value") or ""
                    if form["freight_id"]=="0":
                        raise ValueError("运费模板编号为占位值")
                    exact.click(timeout=5000)
                    return
                numbered = page.locator(".ecom-g-select-item-option[data-value]:visible")
                if numbered.count():
                    exact = page.locator(f'.ecom-g-select-item-option[data-value="{fid}"]:visible')
                    if exact.count() != 1:
                        raise ValueError("运费模板编号缺失或重复，请核对店内模板")
                    label = exact.inner_text().strip()
                    if not label or (form.get("freight") and form["freight"]!=label):
                        raise ValueError("运费模板编号与名称冲突")
                    exact.click(timeout=5000)
                    form["freight"] = label
                    return
            finally:
                page.keyboard.press("Escape")
    if not form.get("freight") or not _field(page, "运费模板", [form["freight"]]):
        raise ValueError("未找到可确认的运费模板")


def _fill_composition(page, label, values):
    """影刀流程 48 按纤维名称对应比例。无法确定唯一输入行时不可按列表位置猜测。"""
    box = page.locator(f'[attr-field-id={json.dumps(label, ensure_ascii=False)}]:visible')
    if sum(Decimal(str(v)) for v in values.values()) != 100:
        raise ValueError(f"「{label}」成分合计不等于 100%")
    if any(not 0 < Decimal(str(value)) <= 100 for value in values.values()):
        raise ValueError("面料成分占比超出范围")
    trigger = box.locator(".aurora-select:visible")
    if trigger.count():
        # 影刀流程 48 的搜索框和已选行在弹层内。先清除不属于本任务的预填成分。
        trigger.hover(timeout=4000)
        clear = box.locator('[aria-label="close-circle"]:visible,[data-icon="close-circle"]:visible,.aurora-select-clear:visible')
        if clear.count():
            clear.click(timeout=4000)
        trigger.click(timeout=4000)
        search = page.locator('input.aurora-input[placeholder="搜索材质"]:visible')
        rows = page.locator(".aurora-dorami-composition-select-selected-row:visible")
        for fiber, pct in values.items():
            row = rows.filter(has=page.get_by_text(fiber, exact=True))
            if not row.count():
                search.fill(fiber, timeout=5000)
                page.locator(".aurora-dorami-composition-select-option-label:visible").filter(
                    has_text=_exact(fiber)).click(timeout=5000)
            field = row.locator("input:visible:not([type=search],[type=checkbox])")
            field.fill(str(pct), timeout=5000)
            field.blur()
            if not field.input_value() or Decimal(field.input_value())!=Decimal(str(pct)):
                raise ValueError("面料行占比未生效")
        if rows.count()!=len(values):
            raise ValueError("面料存在额外的预填成分")
        popup = search.locator('xpath=ancestor::*[.//*[contains(@class,"composition-select-selected-row")]][1]')
        confirm = popup.get_by_role("button", name="确定", exact=True)
        if confirm.count():
            confirm.click(timeout=4000)
        else:
            page.keyboard.press("Escape")
            if search.count():
                box.click(position={"x": 2, "y": 2}, timeout=4000)
        return
    for fiber, pct in values.items():
        name = box.get_by_text(fiber, exact=True)
        if not name.count():
            _field(page, label, [fiber])
        row = name.locator("xpath=ancestor::*[.//input[not(@type='search') and not(@type='hidden')]][1]")
        entry = row.locator('input:visible:not([type="search"],[type="checkbox"],[type="radio"])')
        if entry.count() != 1:
            raise ValueError(f"「{label}」未找到唯一的成分含量输入框")
        entry.fill(str(pct), timeout=5000)
        entry.blur()


def _sales_group(page, name):
    """属性区也有同名字段。以商品规格区实际出现的输入框作为添加完成的依据。"""
    root = page.locator('[attr-field-id="商品规格"]:visible')
    # 影刀流程 50、51 的标题可能是 specName 或只带 title 的选中项。
    # 先等表单渲染，避免把加载中的组误判为需要新增的规格。
    if not root.count():
        root = page.locator('[data-guide="goods-spec-detail"]:visible, [class*="graySpecList"]:visible').first
    _step("等待商品规格区域", lambda: root.wait_for(timeout=10000))
    boxes = root.locator('[class*="skuNameBox"]:visible')
    if not boxes.count() and root.locator('[attr-field-id^="spec_detail_"][attr-field-id$="_name"]:visible').count():
        # 旧版 XML 使用 spec_detail_1_name 等编号，限定在销售规格区，不能命中类目属性。
        boxes = root.locator('[attr-field-id^="spec_detail_"][attr-field-id$="_name"]:visible')
    label = root.get_by_text(name, exact=True).and_(root.locator(':visible'))
    title = boxes.get_by_title(name, exact=True).and_(root.locator(':visible'))
    header = boxes.filter(has=page.get_by_text(name, exact=True)).or_(boxes.filter(has=page.get_by_title(name, exact=True)))
    if not header.count() and not label.count():
        # 口水巾页面点击添加后只插入空白组。重试时复用该组，避免耗尽规格名额。
        blank = boxes.locator(".ecom-g-select-selector:visible").filter(
            has=page.locator(".ecom-g-select-selection-placeholder"))
        menu = page.locator('[role="option"]:visible, [role="menuitem"]:visible, '
                            '.ecom-g-dropdown-menu-item:visible, .ecom-g-select-item-option:visible, .ecom-g-menu-item:visible')
        option = menu.filter(has_text=_exact(name))
        if not blank.count():
            add = root.get_by_role("button", name="添加规格类型")
            _step("打开添加规格类型", lambda: add.click(timeout=6000))
            # 旧版直接弹菜单，新版先渲染空选择器。
            _step("等待规格类型选择器", lambda: blank.or_(option).first.wait_for(timeout=6000))
        if blank.count():
            popup = page.locator(".ecom-g-select-dropdown:visible")
            if not popup.count():
                _step("展开空白规格类型", lambda: blank.click(timeout=4000))
            create = popup.get_by_text("创建类型", exact=True)
            editor = popup.locator('input[placeholder="请输入规格类型"]:visible')
            standard = popup.locator(".ecom-g-select-item-option:visible, [role=option]:visible").filter(has_text=_exact(name))
            _step(f"等待规格类型「{name}」", lambda: standard.or_(create).or_(editor).first.wait_for(timeout=6000))
            if standard.count():
                option = standard
            else:
                # 仅使用网页明确提供的创建入口，不改变已有规格或猜测替代类型。
                if not editor.count():
                    create.click(timeout=4000)
                editor.fill(name, timeout=4000)
                option = popup.locator('[class*="popupFooter"] [alt="确认"]:visible')
        _step(f"选择规格类型「{name}」", lambda: option.click(timeout=6000))
    _step(f"等待规格标题「{name}」", lambda: label.or_(title).first.wait_for(timeout=8000))
    if header.count() > 1:
        raise ValueError(f"销售规格组「{name}」重复，无法确定输入位置")
    anchor = header if header.count() else label.first
    # 只在标题所在的最小规格块内寻找新增框。禁止跨到相邻组或覆盖已填写的规格。
    section = anchor.locator('xpath=ancestor::div[.//*[contains(@class,"skuValueBox") or '
                             'contains(@class,"cascader-picker-show-search") or '
                             'contains(@class,"forCreate") or @placeholder="请输入规格"]][1]')
    if section.locator('[class*="skuNameBox"]:visible').count() > 1:
        raise ValueError(f"销售规格组「{name}」没有独立的输入区域")
    create = section.locator('[class*="forCreate"]:visible')
    area = create if create.count() else section
    entry = (create.locator('input:visible, textarea:visible') if create.count() else
             section.locator('[class*="cascader-picker-show-search"] input:visible, '
                             'input[placeholder="请输入规格"]:visible'))
    # 部分新版级联框点击后才创建搜索输入框。
    picker = area.locator('[class*="cascader-multiple-wrapper"]:visible')
    if not entry.count() and picker.count() == 1:
        picker.click(timeout=4000)
    _step(f"等待规格输入框「{name}」", lambda: entry.first.wait_for(timeout=6000))
    # 仅允许同一个计量组件内存在多个空白模块，普通属性仍要求唯一输入位置。
    if create.count()==1 and entry.count()>1 and create.locator(".ecom-g-sp-input input:visible").count()==entry.count():
        return entry.first
    if entry.count() != 1 or entry.first.input_value(timeout=3000).strip():
        raise ValueError(f"销售规格组「{name}」未找到唯一空白输入框")
    return entry.first


def _virtual_sku_positions(page, holder, rows, form):
    """抖店虚拟表格会回收离屏行，逐屏按行键去重，记录每个规格可见时的滚动位置。"""
    expected = [tuple(sku.get("axes") or [sku["name"]]) for sku in form["skus"]]
    found, labels, excluded = {}, set(), {}
    deadline = monotonic() + 30
    holder.evaluate("e=>e.scrollTop=0")
    while monotonic() < deadline:
        # 新行挂载后实测高度会替换估算高度，每轮都重新计算底部。
        page.wait_for_timeout(180)
        top, height, end = holder.evaluate("e=>[e.scrollTop,e.clientHeight,e.scrollHeight-e.clientHeight]")
        # 同时读行键、各维和在售开关。首轮只记录，不在检查完整列表前修改可售状态。
        entries = rows.evaluate_all("""(rs,width)=>(""" + _ROW_INFO + """)(rs,width).map(
            ([values,state,i])=>[rs[i].dataset.rowKey,values,state])""",len(expected[0]))
        page_keys = set()
        for key, cells, state in entries:
            if not key or key in page_keys or not all(cells):
                raise ValueError("虚拟价格表缺少唯一行标识或规格名称")
            page_keys.add(key)
            combo = tuple(cells)
            if key in found and found[key][0] != combo:
                raise ValueError("价格表滚动期间规格发生变化")
            found.setdefault(key, (combo, top))
            labels.update(cells)
            if combo not in expected:
                if len(combo)<2 or state not in ("true","false") or any(
                        value not in {c[i] for c in expected} for i,value in enumerate(combo)):
                    raise ValueError("价格表与任务不一致，无法确认额外组合的在售开关")
                excluded[key] = combo
            elif state=="false":
                raise ValueError("任务中的在售规格在网页已停用")
        if top >= end - 1:
            break
        holder.evaluate("e=>e.scrollTop+=Math.max(1,e.clientHeight*0.75)")
    else:
        raise ValueError("滚动价格表未到底，无法确认全部规格")
    if len(set(combo for combo,_ in found.values()))!=len(found):
        raise ValueError("价格表与任务不一致，存在重复规格组合")
    positions = {combo:y for key,(combo,y) in found.items() if key not in excluded}
    if len(positions) != len(expected) or set(positions) != set(expected):
        missing = next((name for name in expected if name not in positions), "重复或多余规格")
        raise ValueError(f"价格表与任务不一致，读取 {len(found)}/{len(expected)} 行，请核对「{missing}」")
    for group in form["groups"]:
        for spec in group["spec_values"]:
            if spec["name"] not in labels:
                raise ValueError(f"价格表缺少规格「{spec['name']}」")
    for key, combo in reversed(excluded.items()):
        holder.evaluate("(e,y)=>e.scrollTop=y",found[key][1])
        row = holder.locator(f'tr[data-row-key={json.dumps(key,ensure_ascii=False)}]:visible')
        row.wait_for(timeout=4000)
        values, state, _ = row.evaluate_all(_ROW_INFO,len(combo))[0]
        if tuple(values)!=combo or state not in ("true","false"):
            raise ValueError("额外组合在滚动后发生变化")
        _disable_combo(row, form, combo)
    return positions


def _measure_fields(page, area, parts):
    """影刀单品编辑器中品名、数量和包装各有独立输入框，单位取自当前类目模块。"""
    inputs = area.locator(".ecom-g-sp-input input:visible")
    if inputs.count()!=len(parts):
        raise ValueError("计量规格模块数量不一致")
    for index, part in enumerate(parts):
        entry = inputs.nth(index)
        unit = part.get("unit_name")
        if unit:
            block = entry.locator('xpath=ancestor::*[.//select or .//*[contains(@class,"select-selection-item")] or .//span[@title]][1]')
            if block.locator(".ecom-g-sp-input input:visible").count()>1:
                raise ValueError("计量单位无法对应唯一输入框")
            native = block.locator("select:visible")
            if native.count():
                native.select_option(label=unit, timeout=4000)
                actual = native.locator("option:checked").text_content().strip()
            else:
                selected = block.locator(".ecom-g-select-selection-item:visible,span[title]:visible")
                if selected.inner_text(timeout=4000).strip()!=unit:
                    selected.click(timeout=4000)
                    page.locator(".ecom-g-select-item-option:visible").filter(has_text=_exact(unit)).click(timeout=4000)
                actual = selected.inner_text().strip()
            if actual!=unit:
                raise ValueError("计量单位回读不一致")
        entry.fill(str(part["value"]), timeout=4000)
        entry.blur()
        if entry.input_value()!=str(part["value"]):
            raise ValueError("计量数量回读不一致")
    confirm = area.get_by_role("button", name="确定", exact=True)
    if confirm.count():
        confirm.click(timeout=4000)
    else:
        inputs.last.press("Enter", timeout=4000)


def _prepare_groups(page, groups):
    """仅清理本轮新建页面生成的预填值。标识不清或涉及店铺模板时不执行删除。"""
    root = _box(page, "商品规格")
    headers = root.locator('[class*="skuNameBox"]:visible [class*="specName"]:visible')
    names = [group["name"] for group in groups]
    def current():
        return [v.strip() for v in headers.all_inner_texts()]
    if not headers.count():
        return
    if len(set(current()))!=headers.count() or len(names)!=len(set(names)):
        raise ValueError("规格标题重复，不能自动整理")
    for i in reversed(range(headers.count())):
        title = current()[i]
        if not title:
            continue
        section = headers.nth(i).locator('xpath=ancestor::div[.//*[contains(@class,"skuValue") or contains(@class,"specOperations")]][1]')
        if section.locator('[class*="skuNameBox"]:visible').count()>1:
            raise ValueError("规格组边界不明确")
        if title not in names:
            delete = section.locator('[class*="specOperations"] :is([title="删除"],[aria-label="删除"]):visible').or_(
                section.get_by_text("删除", exact=True))
            if delete.count()!=1:
                raise ValueError("未找到唯一的预填规格删除入口")
            ensure_lease()
            delete.click(timeout=4000)
            modal = page.locator('[role=dialog]:visible,.ecom-g-modal:visible').filter(has_text="规格")
            if modal.count() and "模板" not in modal.inner_text():
                modal.get_by_role("button",name="删除",exact=True).click(timeout=4000)
            headers.filter(has_text=_exact(title)).wait_for(state="hidden",timeout=4000)
            continue
        wanted = {v["name"] for v in groups[names.index(title)]["spec_values"]}
        values = section.locator('[class*="skuValue"] span.ecom-g-input-group:visible')
        for item in reversed(values.all()):
            entry = item.locator("input:visible")
            if entry.count()!=1 or entry.input_value().strip() in wanted|{""}:
                continue
            item.hover(timeout=4000)
            remove = item.locator('xpath=ancestor::*[.//*[contains(@class,"sp-icon-parcel")]][1]').locator('[class*="sp-icon-parcel"]:visible')
            if remove.count()!=1:
                raise ValueError("预填规格值无法安全移除")
            ensure_lease()
            remove.click(timeout=4000)
    # 采用任务的维度顺序，避免首维规格图被绑定到尺码。
    for i, title in enumerate([n for n in names if n in current()]):
        for _ in range(headers.count()):
            pos = current().index(title)
            if pos==i:
                break
            section = headers.nth(pos).locator('xpath=ancestor::div[.//*[contains(@class,"specOperations")]][1]')
            section.get_by_text("上移",exact=True).click(timeout=4000)
            headers.nth(pos-1).filter(has_text=_exact(title)).wait_for(timeout=4000)


def _reconcile_rows(page, rows, form):
    """仅关闭新建页由平台自动补出的组合，必须有独立的在售开关，不能拿零库存替代。"""
    wanted = {tuple(s.get("axes") or [s["name"]]) for s in form["skus"]}
    width = len(next(iter(wanted)))
    entries = rows.evaluate_all(_ROW_INFO, width)
    combos = [tuple(c) for c, _, _ in entries]
    if not wanted.issubset(combos) or len(set(combos))!=len(combos):
        raise ValueError("网页组合重复或缺少在售规格")
    for combo, state, index in reversed(entries):
        if tuple(combo) in wanted:
            if state=="false":
                raise ValueError("任务中的在售规格在网页已停用")
            continue
        if state not in ("true","false") or any(v not in {c[i] for c in wanted} for i,v in enumerate(combo)):
            raise ValueError("网页存在无法核对的多余规格")
        row = rows.nth(index)
        if rows.evaluate_all(_ROW_INFO,width)[index][0]!=combo:
            raise ValueError("调整期间规格顺序发生变化")
        _disable_combo(row, form, tuple(combo))


def _disable_combo(row, form, combo):
    """按行确认开关，不操作商品级开关。终检仍须逐行排除重新启用的组合。"""
    control = row.locator('td.attr-column-field_status [role=switch],td.attr-column-field_status input[type=checkbox],td.attr-column-field_is_show [role=switch]')
    _toggle(control, False, True)
    form.setdefault("excluded_combos", set()).add(combo)


def _fill_skus(page, form):
    # 影刀流程 31 的表格可能按平台推荐顺序重排，价格、库存、编码必须按名称绑定。
    rows = page.locator("tr.ecom-g-table-row.row-vertical-top:visible")
    manual = page.get_by_text("切换手动填写", exact=True)
    if manual.is_visible():
        manual.click()
    groups = form["groups"]
    multi = any(len(g["spec_values"]) != 1 for g in groups[1:]) or any(s.get("axes") for s in form["skus"])
    if not groups or (multi and any(len(s.get("axes", [])) != len(groups) for s in form["skus"])):
        raise ValueError("网页无法唯一绑定多维规格与价格行")
    if form.get("new_editor"):
        _prepare_groups(page, groups)
        if any(v.get("measure_info") for group in groups for v in group["spec_values"]):
            # 流程 53 先切换计量规则再获取模块，切换会重新挂载输入框。
            root = _box(page, "商品规格")
            rule = root.get_by_text("选择规则", exact=True)
            settings = root.get_by_text("规格设置", exact=True)
            if not rule.count() and settings.count()==1 and not root.locator(".ecom-g-sp-input input:visible").count():
                settings.click(timeout=4000)
            if rule.count():
                area = rule.locator('xpath=ancestor::*[.//*[contains(@class,"select-selector")]][1]')
                if not area.get_by_text("单品",exact=True).count():
                    area.locator(".ecom-g-select-selector:visible").click(timeout=4000)
                    page.locator(".ecom-g-select-dropdown:visible").get_by_text("单品",exact=True).click(timeout=4000)
                    area.get_by_text("单品",exact=True).wait_for(timeout=4000)
    # 同名值可能同时出现在不同列，按列判断是否已经建好。
    for axis, group in enumerate(groups):
        name = group["name"]
        get_logger("doudian.publish.auto").info("步骤:网页发布 规格组 %s，共 %d 项", name, len(group["spec_values"]))
        entry = _step(f"定位销售规格组「{name}」", _sales_group, page, name)
        for spec in group["spec_values"]:
            value = spec["name"]
            match = page.locator(f"td.attr-column-field_spec_{axis}").filter(has_text=_exact(value)) if multi else page.get_by_text(value, exact=True)
            if rows.filter(has=match).count():
                continue
            # 中国码、均码等层级可能重名，要先选父项再选叶子。
            parent = spec.get("type_name")
            if not parent and "鞋码" in name and page.locator('[class*="leftItem"]:visible').filter(has_text=_exact("中国码")).count():
                parent = "中国码"
            if parent and parent!="自定义":
                entry.click(timeout=4000)
                branch = page.locator('[class*="leftItem"]:visible,.ecom-g-cascader-menu-item:visible').filter(has_text=_exact(parent))
                if branch.count():
                    branch.click(timeout=4000)
                    page.locator('[class*="rightItem"]:visible,[class*="groupItem"]:visible,.ecom-g-cascader-menu:visible:last-child .ecom-g-cascader-menu-item:visible').filter(has_text=_exact(value)).click(timeout=5000)
                    confirm = page.locator('[class*="popupFooter"]:visible button:visible').filter(has_text=_exact("确定"))
                    if confirm.count():
                        confirm.click(timeout=4000)
                    continue
            parts = (spec.get("measure_info") or {}).get("values")
            if parts:
                area = entry.locator('xpath=ancestor::*[contains(@class,"forCreate") or contains(@class,"ecom-g-input-group")][1]')
                if area.locator(".ecom-g-sp-input input:visible").count():
                    _step("填写单品计量规格", _measure_fields, page, area, parts)
                    continue
            _step(f"填写销售规格「{name}」", lambda: entry.fill(value, timeout=6000))
            option = page.locator(".ecom-g-cascader-menu-item:visible").filter(has_text=_exact(value))
            if spec.get("measure_info"):
                # 计量规格只能选择平台识别的完整标准值，不把单位串降为自定义文本。
                option.click(timeout=6000)
            elif option.count():
                option.click()
            else:
                entry.press("Enter")
    # 影刀流程 31 在普通区域不可编辑时切换到全屏。终检使用同一张可见表格。
    if not rows.locator("td.attr-column-field_price input:visible").count():
        expand = _box(page, "价格与库存").get_by_text("全屏", exact=True)
        if expand.count()==1:
            expand.click(timeout=4000)
            rows.locator("td.attr-column-field_price input:visible").first.wait_for(timeout=5000)
            form["fullscreen"] = True
    holder = page.locator(".ecom-g-table-tbody-virtual-holder:visible").filter(has=rows)
    positions = {}
    if holder.count():
        positions = _step("滚动核对价格表", _virtual_sku_positions, page, holder, rows, form)
    else:
        for group in groups:
            for spec in group["spec_values"]:
                name = spec["name"]
                _step(f"等待价格行「{name}」", lambda: rows.filter(has=page.get_by_text(name, exact=True)).first.wait_for(timeout=8000))
        if multi:
            _reconcile_rows(page, rows, form)
        elif rows.count() != len(form["skus"]):
            raise ValueError("网页规格行与任务数量不一致")
    if any(s.get("_spec_path") for s in form["skus"]):
        switch = page.locator('[class*="specPic"] button[role="switch"][aria-checked="false"]:visible')
        if switch.count():
            switch.click(timeout=5000)
            # 仅确认与规格图开关有关的弹窗，不操作其他业务确认框。
            modal = page.locator('.ecom-g-modal:visible,[role=dialog]:visible').filter(has_text="规格图")
            enable = modal.get_by_role("button", name="开启", exact=True)
            for _ in range(10):
                if enable.count():
                    enable.click(timeout=4000)
                    enable.wait_for(state="hidden",timeout=4000)
                    break
                page.wait_for_timeout(100)
    uploaded = {}
    for pos, sku in enumerate(form["skus"], 1):
        get_logger("doudian.publish.auto").info("步骤:网页发布 规格图与价格库存 第 %d 行", pos)
        combo = tuple(sku.get("axes") or [sku["name"]])
        row = rows
        if multi and not positions:
            indexes = [idx for values, _, idx in rows.evaluate_all(_ROW_INFO,len(combo)) if tuple(values)==combo]
            if len(indexes)!=1:
                raise ValueError("无法定位唯一的规格组合")
            row = rows.nth(indexes[0])
        elif positions:
            for axis, value in enumerate(combo):
                row = row.filter(has=page.locator(f"td.attr-column-field_spec_{axis}").filter(has_text=_exact(value)))
            if positions and not row.count():
                holder.evaluate("(e,y)=>e.scrollTop=y", positions[combo])
            _step(f"定位价格行「{sku['name']}」", lambda: row.wait_for(timeout=5000))
        else:
            row = rows.filter(has=page.get_by_text(sku["name"], exact=True))
        if sku.get("_spec_path") and combo[0] in uploaded:
            # 同一颜色的多个尺码共享图片，文件名不同也必须核对内容。
            sku["_shared_picture"] = True
            sku["_picture_token"] = uploaded[combo[0]]["_picture_token"]
            if Path(uploaded[combo[0]]["_spec_path"]).read_bytes() != Path(sku["_spec_path"]).read_bytes():
                raise ValueError("同一首维规格配置了不同规格图")
        elif sku.get("_spec_path"):
            # 影刀流程 41 的图片入口在规格输入框的下一个兄弟节点，旧版表单则放在价格行内。
            groups = page.locator('[class*="skuValue"] span.ecom-g-input-group:visible')
            matches = [group for group in groups.all() if combo[0] in
                       group.locator("input").evaluate_all("nodes => nodes.map(node => node.value)")]
            if len(matches) > 1:
                raise ValueError("同名规格图位置不唯一")
            source = matches[0] if matches else page.locator(
                '[class*="cascader-picker-show-search"]:visible'
            ).filter(has_text=_exact(combo[0]))
            upload = source.locator("xpath=following-sibling::*[1]")
            if upload.count():
                uploaded[combo[0]] = sku
                sku["_shared_picture"] = True
            else:
                # 旧表格每行单独上传，不能把上一行的同色图片视为本行已有。
                upload = row.locator('[class*="specPic"] label:visible, [class*="specPic"] button:visible, td.attr-column-field_sku_pic label:visible, label:has(input[type=file]):visible')
            # 已有预览无法证明是本次图片，不能把旧图当作新上传结果。
            old_token = _picture_token(page, combo[0], None if sku.get("_shared_picture") else row)
            with page.expect_file_chooser(timeout=10000) as event:
                upload.click(timeout=7000)
            event.value.set_files(sku["_spec_path"])
            deadline = monotonic()+30
            while monotonic()<deadline:
                token = _picture_token(page, combo[0], None if sku.get("_shared_picture") else row)
                if token and token!=old_token and not token.startswith("blob:") and not page.locator(".ecom-g-upload-list-item-uploading:visible").count():
                    sku["_picture_token"] = token
                    break
                page.wait_for_timeout(200)
            else:
                raise ValueError("规格图预览未确认")
        # XML 中价格、库存共用数字输入框，按列名取值，避免表格增加列后把价格写成库存。
        columns = [("price", "price"), ("stock_info", "stock"), ("code", "code")]
        if sku.get("barcode"):
            columns.append(("barcode", "barcode"))
        for column, key in columns:
            field = row.locator(f'td.attr-column-field_{column} input:visible')
            _step(f"填写规格「{sku['name']}」的{column}", lambda: field.fill(str(sku[key]), timeout=5000))
            field.blur()
            actual = field.input_value()
            if actual != str(sku[key]):
                # 网页可能把 19.9 格式化成 19.90，编码仍需逐字相等。
                if key in ("code", "barcode") or Decimal(actual) != Decimal(str(sku[key])):
                    raise ValueError(f"网页规格「{sku['name']}」的{column}回读不一致")


def _submit_page(page, shop, receipt, form=None):
    # 先独占回执再点击。断网或未收到商品 ID 时保留占位，避免下次重跑重复发布。
    def created(response):
        url = urlsplit(response.url)
        return (url.scheme == "https" and url.hostname == "fxg.jinritemai.com"
                and url.path == "/product/tproduct/addWithSchema" and response.request.method == "POST")

    submit = page.get_by_role("button", name="发布商品", exact=True)
    if form and "audit" in form:
        _step("提交前检查全部可见表单", _validate_form, page, form)
    submit.click(trial=True, timeout=15000)
    _guard(page, shop)
    if form and form.get("category"):
        _step("提交前复核类目", _check_editor_category, page, form["category"])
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
            get_logger("doudian.publish.auto").info("步骤:网页发布 点击发布商品，等待创建接口回执")
            submit.click(timeout=10000)
    except Exception:
        if (not clicked and not (form or {}).get("reserved")
                and receipt.read_text(encoding="ascii") == "browser-pending"):
            receipt.unlink()
        raise
    response = event.value
    body = response.json()
    data = body.get("data")
    pid = str(data.get("product_id") or "") if isinstance(data, dict) else ""
    if (response.status != 200 or str(body.get("code")) != "0" or str(body.get("st", 0)) != "0"
            or str(body.get("errno", 0)) != "0" or not pid.isdecimal() or int(pid) <= 0):
        code = _safe_reason(body.get("code"))
        msg = _safe_reason(body.get("msg"))
        raise ValueError(f"网页未确认创建商品，HTTP {response.status}，code={code}，{msg}，请先在店铺核对，勿重复发布")
    return pid


def _safe_reason(text):
    # 只保留短业务提示。浏览器调用栈、网址和凭据都不能进入任务错误或飞书备注。
    line = str(text or "").splitlines()[:1]
    msg = line[0][:160] if line else ""
    if re.search(r"(?i)https?://|token|cookie|authorization|password|签名|密码|[a-z0-9_-]{32,}", msg):
        return "详情含敏感字段，已隐藏"
    return msg


@contextmanager
def _stage(label):
    log = get_logger("doudian.publish.auto")
    start = monotonic()
    log.info("步骤:网页发布 开始 %s", label)
    try:
        yield
    except LeaseLost:
        raise
    except Exception as exc:
        kind = type(exc).__name__
        if kind == "TimeoutError":
            reason = "超时"
        elif type(exc) is ValueError:
            reason = "失败：" + _safe_reason(exc)
        else:
            reason = "失败（" + kind + "）"
        detail = label + reason
        log.error("步骤:网页发布 %s，耗时 %.1f 秒", detail, monotonic() - start)
        raise ValueError(detail) from exc
    else:
        log.info("步骤:网页发布 完成 %s，耗时 %.1f 秒", label, monotonic() - start)


def _step(label, action, *args):
    with _stage(label):
        result = action(*args)
        if action is _field and not result:
            get_logger("doudian.publish.auto").info("步骤:网页发布 %s，%s", label, "未找到控件" if result is False else "无待填值")
        return result


def _category_path(category):
    names = [category.get(k + "_cname") for k in ("first", "second", "third", "fourth")]
    names = [s.strip() for s in names if s and s.strip()]
    if not names:
        raise ValueError("当前类目缺少完整名称")
    # 类目名自身可能含斜线，例如安睡裤/安心裤，不能对整串按斜线拆分。
    path = re.compile(r"^\s*" + r"\s*[>/＞]\s*".join(re.escape(s) for s in names) + r"\s*$")
    label = " > ".join(names)
    return names, path, label


def _check_editor_category(page, category, *, timeout_ms=45000):
    """发布按钮早于异步表单出现，等待实际类目连续两次匹配后再继续。"""
    _, path, label = _category_path(category)
    # waai030 编辑页的 currentCategory 节点只含已选路径。排除 Wrapper、推荐卡片和隐藏旧表单。
    box = page.locator('[attr-field-id="商品类目"]:visible')
    current = box.locator('[class*="currentCategory__"]:visible')
    deadline = monotonic() + timeout_ms / 1000
    matched = False
    last = ""
    while monotonic() < deadline:
        # all_inner_texts 每轮重新取快照，避免渲染期间节点被销毁后单次读取又等待默认超时。
        fields = box.all_inner_texts()
        values = current.all_inner_texts() if len(fields) == 1 else []
        text = (values or fields)[0] if len(fields) == 1 and len(values) <= 1 else ""
        value = re.sub(r"^[*\s]*商品类目[：:\s]*", "", text)
        value = re.split(r"\s*(?:修改类目|重新选择|切换类目|修改|编辑)\s*", value, maxsplit=1)[0].strip()
        last = re.sub(r"\s*\n+\s*", " > ", value)
        ok = bool(path.fullmatch(value) or path.fullmatch(last))
        if matched and ok:
            get_logger("doudian.publish.auto").info("步骤:编辑页类目核对通过 %s", label)
            return
        matched = ok
        page.wait_for_timeout(250)
    if last and not matched:
        raise ValueError(f"编辑页类目不符，目标={label}，页面={_safe_reason(last)}")
    raise ValueError(f"编辑页未读取到稳定的商品类目，目标={label}，等待 {timeout_ms / 1000:g} 秒")


def _confirm_web_category(page, form):
    """标题和图片会异步触发推荐。允许重新选择一次，绝不重复提交类目申请。"""
    category = form["category"]
    _, path, label = _category_path(category)
    applied = False
    for attempt in range(2):
        if not attempt:
            applied = _select_web_category(page, category)
        else:
            get_logger("doudian.publish.auto").warning("步骤:网页类目发生变化，重新核对 %s", label)
            _select_web_category(page, category, allow_apply=not applied)
        # 切类目时标品区会销毁后重建。没有标品区的类目可继续，有标品区则回读必填字段。
        panel = page.locator('[attr-field-id="category_properties"]:visible')
        selected = page.locator('[class*="itemSelected"]:visible, [aria-selected="true"]:visible').filter(has_text=path)
        for _ in range(8):
            page.wait_for_timeout(250)
            if not selected.count():
                break
        if not selected.count():
            continue
        # 流程 25 的资质品牌可能折叠在“手动选择”后，只操作当前标品区。
        manual = panel.get_by_role("button", name="手动选择", exact=True)
        if not manual.count() and page.get_by_text("选择标品", exact=True).is_visible():
            manual = page.get_by_role("button", name="手动选择", exact=True)
        if manual.count() and not _box(page, "品牌").count():
            manual.click(timeout=5000)
            _box(page, "品牌").or_(_box(page, "产品名称")).first.wait_for(timeout=6000)
        if panel.count() or page.get_by_text("选择标品", exact=True).is_visible():
            for key in ("品牌", "产品名称"):
                box = page.locator(f'[attr-field-id="{key}"]:visible')
                values = form["properties"].get(key)
                if not box.count() and not panel.count():
                    _step("等待标品控件", lambda: panel.locator("input:visible").first.wait_for(timeout=6000))
                if not box.count() and key not in panel.inner_text() and not values:
                    continue
                if not values and box.count() and "*" not in box.inner_text() and "必填" not in box.inner_text():
                    continue
                if not values or not _step("填写标品" + key, _field, page, key, values):
                    raise ValueError(f"标品「{key}」缺少任务值或输入控件")
                # 搜索词不代表已选中品牌，只有产品名称允许保留自由文本。
                current = box.locator("input:visible").evaluate_all("items => items.map(i => i.value.trim())")
                if not box.get_by_text(values[0], exact=True).and_(page.locator(":visible")).count() and not (key == "产品名称" and values[0] in current and box.locator("input:visible:not([type=search])").count()):
                    raise ValueError(f"标品「{key}」回读不一致")
        if selected.count():
            errors = panel.locator(".ecom-g-form-item-explain-error:visible").all_inner_texts()
            if errors:
                raise ValueError("标品校验未通过：" + _safe_reason("、".join(errors)))
            return
    raise ValueError(f"平台刷新后已选类目发生变化，目标={label}，停止生成")


def _appeal_result(tree, names, path):
    """保留旧版路径文本，兼容新版逐级 span 与空图标交替出现的搜索结果。"""
    items = tree.locator('div[class*="resultItem"]:visible')
    # 044、048、050 实机的分隔图标没有文本。按子节点位置核对每一层，
    # 避免把拼接后相同、实际父类目不同的选项当成同一条路径。
    structured = items
    for index, name in enumerate(names):
        last = ":last-child" if index == len(names) - 1 else ""
        child = f":scope > span:nth-child({2 * index + 1}){last}"
        structured = structured.filter(has=tree.page.locator(child).filter(has_text=_exact(name)))
    return items.filter(has_text=path).or_(structured)


def _select_web_category(page, category, *, allow_apply=True):
    """影刀流程 25、56 先找推荐项，申请时只用末级名称搜索，按全路径选中。"""
    names, path, label = _category_path(category)
    applied = False
    choice = page.get_by_text(path).and_(page.locator(":visible"))
    more = page.get_by_role("button", name="更多推荐", exact=True)
    apply = page.get_by_text("发起申请", exact=True).and_(page.locator(":visible"))
    # 标题失焦后推荐列表异步刷新，等待可操作入口，展开后重新查找目标。
    _step("等待类目推荐", lambda: choice.or_(more).or_(apply).first.wait_for(timeout=15000))
    if not choice.count() and more.is_visible():
        _step("展开更多推荐", lambda: more.click(timeout=6000))
    if not choice.count():
        _step("查找推荐或申请入口 " + label, lambda: choice.or_(apply).first.wait_for(timeout=10000))
    selected = page.locator('[class*="itemSelected"]:visible, [aria-selected="true"]:visible').filter(has_text=path)
    if choice.count():
        if not selected.count():
            _step("选择推荐类目 " + label, lambda: choice.click(timeout=8000))
    else:
        if not allow_apply:
            raise ValueError("已申请的类目发生变化，请核对页面，不重复申请")
        applied = True
        _step("发起类目申请", lambda: apply.click(timeout=6000))
        tree = page.locator('div[class*="treeSelectContent"]:visible')
        search = tree.locator('input[class*="searchInput"]:visible')
        _step("搜索申请类目 " + names[-1], lambda: search.fill(names[-1], timeout=8000))
        result = _appeal_result(tree, names, path)
        _step("匹配申请类目 " + label, lambda: result.click(timeout=10000))
        # 将确认按钮限定到搜索框所在的弹层，避免误点其他弹窗或最终发布按钮。
        dialog = search.locator('xpath=ancestor::*[not(self::body or self::html) and .//button[normalize-space(.)="申请" or normalize-space(.)="确认"]][1]')
        confirm = dialog.get_by_role("button", name=re.compile("^(申请|确认)$"))
        ensure_lease()
        _step("确认类目申请", lambda: confirm.click(timeout=6000))
        second = page.locator(".ecom-g-modal-confirm-btns:visible button.ecom-g-btn-primary:visible")
        _step("等待类目申请结果", lambda: second.or_(selected).first.wait_for(timeout=8000))
        if second.count():
            # 二次确认只能用于类目申请，避免误确认其他业务提示或验证弹窗。
            modal = second.locator('xpath=ancestor::*[@role="dialog" or contains(@class,"ecom-g-modal-content")][1]')
            if not modal.count() or "类目" not in modal.inner_text():
                raise ValueError("无法确认类目申请弹窗，请人工核对")
            ensure_lease()
            _step("二次确认类目申请", lambda: second.click(timeout=5000))
        _step("关闭类目申请窗口", lambda: search.wait_for(state="hidden", timeout=8000))
    _step("核对已选类目 " + label, lambda: selected.wait_for(timeout=10000))
    return applied


def _extra_media(page, label, paths):
    """影刀流程 20 的视频和包装图均在各自的上传区内，不能使用全页首个文件框。"""
    box = _box(page, label)
    if box.count()!=1 or _previews(box).count():
        raise ValueError(f"{label}上传区域不唯一或已有素材")
    if label=="主图视频":
        ai = box.get_by_text("开启AI自动生成", exact=True).locator("xpath=ancestor::label[1]").locator("input[type=checkbox]")
        if ai.count():
            _toggle(ai, False, True)
        else:
            # 仅处理可回读开关。纯“开启”入口表示尚未开启，不主动申请 AI 服务。
            toggle = box.locator('[role=switch][aria-checked]:visible')
            if toggle.count():
                _toggle(toggle, False, True)
        modal = page.locator('[role=dialog]:visible,.ecom-g-modal:visible').filter(has_text="自动生成")
        if modal.count():
            modal.get_by_role("button", name=re.compile("^(确认关闭|关闭自动生成)$")).click(timeout=4000)
    for index, path in enumerate(paths, 1):
        inputs = box.locator("input[type=file]:not([disabled])")
        if inputs.count()==1:
            inputs.set_input_files(path, timeout=5000)
        else:
            with page.expect_file_chooser(timeout=8000) as chosen:
                target = box.locator("label:visible,button:visible").filter(has_text=_exact("上传"+label))
                if not target.count():
                    target = box.locator('ul label:visible,[class*="uploadButton"]:visible,button[aria-label*="上传"]:visible')
                target.click(timeout=5000)
            chosen.value.set_files(path)
        # 文件选择完成不等于服务端收妥，逐个等待新增预览和上传状态结束。
        deadline = monotonic()+60000
        while monotonic()<deadline:
            if box.locator(".ecom-g-upload-list-item-error:visible").count():
                raise ValueError(f"{label}上传失败")
            if _previews(box).count()==index and not box.locator(".ecom-g-upload-list-item-uploading:visible").count():
                break
            page.wait_for_timeout(200)
        else:
            raise ValueError(f"{label}上传未确认")


def _delivery_choices(page, form):
    """按区域匹配等价时效文案，现货和预售互斥，不把未指定的日期换算为发货承诺。"""
    mode = form.get("controls", {}).get("delivery_mode", "现货")
    options = [("发货模式", [mode])]
    if mode=="现货":
        raw = str(form["days"]).strip()
        parsed = re.fullmatch(r"([1-9]\d*)\s*(天|小时)?(?:内)?(?:发货)?", raw)
        if not parsed:
            raise ValueError("无法识别现货发货时效")
        hours = int(parsed[1]) * (1 if parsed[2]=="小时" else 24)
        values = [f"{hours}小时"]
        if hours%24==0:
            values.append(f"{hours//24}天")
        options.append(("现货发货时间",[v+suffix for v in values for suffix in ("","内","内发货","发货")]))
    options.append(("订单库存计数",[{"1":"下单减库存","2":"付款减库存"}[str(form["reduce_type"])]]))
    form["flags"] = []
    form["flag_scopes"] = {}
    for label, names in options:
        box = _box(page,label)
        region = box if box.count() else page
        exact = re.compile(r"^\s*(?:"+"|".join(map(re.escape,names))+r")\s*$")
        choice = region.locator("label:visible,[role=radio]:visible,[role=checkbox]:visible").filter(has_text=exact)
        if not choice.count() and box.count() and box.locator("select:visible").count():
            labels = [v.strip() for v in box.locator("select option").all_text_contents() if v.strip() in names]
            if len(labels)!=1:
                raise ValueError("发货或库存选项不唯一")
            _field(page,label,labels)
            form.setdefault("properties",{})[label] = labels
            continue
        choice.wait_for(timeout=5000)
        text = choice.inner_text().strip()
        if not choice.evaluate("e=>!!e.querySelector('input:checked') || e.getAttribute('aria-checked')==='true'"):
            choice.click(timeout=5000)
        form["flags"].append(text)
        if box.count():
            form["flag_scopes"][text] = label


def _fill_controls(page, form):
    controls = form.get("controls") or {}
    form.setdefault("switches", {}).update(controls.get("toggles", {}))
    for label, wanted in form.get("switches", {}).items():
        box = _box(page, label)
        if box.count() and label in form.get("optional_switches", []):
            form["optional_switches"].remove(label)
        if box.count() and label not in controls.get("locked_switches", []):
            _step("设置"+label, _toggle, box.locator('[role=switch]:visible,[role=checkbox]:visible,input[type=checkbox]:visible'), wanted, True)
    for label, config in controls.get("optional", {}).items():
        if _box(page, label).count():
            # 已渲染的锁定项也要加入终检，但不能触发点击。
            controls["fields"][label] = config["values"]
    for label, values in controls.get("fields", {}).items():
        if controls.get("optional", {}).get(label, {}).get("locked"):
            continue
        _step("填写"+label, _field, page, label, values)
    if controls.get("weight"):
        _step("填写重量和单位", _weight, page, controls, True)
    for label, record in controls.get("certificates", {}).items():
        _step("填写资质「"+label+"」", _certificate, page, label, record, True)
    for item in controls.get("services", []):
        if item.get("unlisted") and not _box(page,item["key"]).count() and not _box(page,item["label"]).count():
            # 当最终类目根本没有售后组件时，不能把接口构造器的默认项误当作网页已确认的服务。
            form.setdefault("unavailable_services", []).append(item["label"])
            continue
        _step("核对售后服务「"+item["label"]+"」", _service, page, item, True)


def _publish_page(page, shop, receipt, form):
    if form.get("preparation_error"):
        raise ValueError(form["preparation_error"])
    errors = validate_main_image_aspects(pc_paths=[], phone_paths=[], white_paths=[Path(p) for p in form["white"]])
    if errors:
        raise ValueError("；".join(errors))
    if not (form["freight"] or form.get("freight_id")) or not form["pc"]:
        raise ValueError("网页需要人工核对运费模板及首图")
    _step("打开创建商品页", lambda: page.goto(DEFAULT_CREATE_URL, wait_until="domcontentloaded", timeout=30000))
    _step("等待标题输入框", lambda: page.locator("#pg-title-input").wait_for(timeout=20000))
    _step("核对发布店铺", _guard, page, shop)
    # 新版首屏同时提供主图和详情入口。两者均有预览才允许进入下一步。
    first = _box(page,"主图")
    first_detail = _box(page,"商品详情")
    inherited = None
    if first_detail.count() and form["detail"] and first_detail.locator("button:visible").count()==1:
        _upload(page, '[attr-field-id="主图"]:visible', "ul label:visible", None, form["pc"][:1])
        _upload(page, _DETAIL_AREA, "button:visible", None, form["detail"][:1])
        inherited = _first_detail(page)
    else:
        label = "图片" if first.locator("ul label:visible").filter(has_text=_exact("图片")).count() else None
        _upload(page, '[attr-field-id="主图"]:visible', "ul label:visible", label, form["pc"][:1])
    _step("填写商品标题", page.locator("#pg-title-input").fill, form["title"])
    _step("触发类目推荐", page.locator("#pg-title-input").blur)
    _step("确认类目及标品", _confirm_web_category, page, form)
    next_button = page.get_by_role("button", name=re.compile("^(确认信息，继续生成|下一步，生成商品|下一步)$"))
    _step("确认标品信息", lambda: next_button.click(timeout=12000))
    publish = page.get_by_role("button", name="发布商品", exact=True)
    _step("等待商品编辑表单", lambda: publish.wait_for(timeout=45000))
    _step("核对生成后的类目", _check_editor_category, page, form["category"])
    _step("核对发布店铺", _guard, page, shop)
    _step("填写商品标题", page.locator("#pg-title-input").fill, form["title"])
    form.setdefault("audit", {})
    if form["short"]:
        _step("填写导购短标题", _field, page, "导购短标题", [form["short"]])
    pending = {}
    for label, values in form["properties"].items():
        composition = form.get("composition", {}).get(label)
        if composition and not _box(page,label).count():
            pending[label] = values
        elif composition:
            _step("填写成分「" + label + "」", _fill_composition, page, label, composition)
        elif values:
            # 暂未渲染的字段留到表单终检统一列出，避免只返回第一个缺失项。
            if not _step("填写属性「" + label + "」", _field, page, label, values):
                pending[label] = values
    # 父属性选中后才出现的子属性可能在模板里排得更早。只重试未出现的字段。
    for _ in range(min(len(pending), 6)):
        if not pending:
            break
        page.wait_for_timeout(300)
        for label, values in list(pending.items()):
            if label in form.get("composition",{}):
                if _box(page,label).count():
                    _step("填写联动成分",_fill_composition,page,label,form["composition"][label])
                    del pending[label]
            elif _step("填写联动属性「"+label+"」", _field, page, label, values):
                del pending[label]
    main = '[attr-field-id="主图"]:visible'
    # 新版页面从首步继承主图，必须先看到首张预览再追加。
    _step("等待首图继承", lambda: page.locator(main).locator('ul img[src]:visible, ul [style*="background-image"]:visible').first.wait_for(timeout=15000))
    _upload(page, main, 'ul label[class*="button"]:visible', None, form["pc"][1:], offset=1)
    _upload(page, '[attr-field-id="主图3:4"]:visible', 'ul label[class*="button"]:visible', None, form["phone"])
    _upload(page, '[attr-field-id="白底图"]:visible', "ul label:visible", "上传白底图", form["white"])
    for label, paths in form.get("controls", {}).get("media", {}).items():
        _step("上传"+label, _extra_media, page, label, paths)
    _upload_new_details(page, form["detail"], inherited)
    form["new_editor"] = True
    _step("填写销售规格、规格图及价格库存", _fill_skus, page, form)
    if form.get("fullscreen"):
        page.get_by_text("退出全屏", exact=True).click(timeout=5000)
    if form["size_required"]:
        _step("填写并核对尺码表", _size_chart, page, form, True)
    _step("填写发货模式、时效和减库存方式", _delivery_choices, page, form)
    _step("选择运费模板", _fill_freight, page, form)
    _fill_controls(page, form)
    # 文件选择框返回只代表本机文件已选。上传尚未结束或页面标出失败时不能点击发布。
    # 主图和详情上传后可能被联动清空，终检需再次读取同一列表。
    form["media_counts"] = {label: len(form[key]) for key,label in (
        ("pc","主图"), ("phone","主图3:4"), ("white","白底图"), ("detail","商品详情")) if form[key]}
    _step("等待全部图片上传完成", lambda: page.locator(".ecom-g-upload-list-item-uploading:visible").first.wait_for(state="hidden", timeout=60000))
    if page.locator(".ecom-g-upload-list-item-error:visible").count() or page.get_by_text("上传失败", exact=True).count():
        raise ValueError("网页素材上传失败，请检查素材")
    return _step("提交商品并核对回执", _submit_page, page, shop, receipt, form)
