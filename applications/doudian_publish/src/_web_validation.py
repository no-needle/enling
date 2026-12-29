"""抖店网页控件写入及发布前的只读表单检查。

根据当前 DOM 识别动态必填项，核对任务值与网页最终选中值。只带回控件名和问题类别，
不把页面正文、商品输入、登录信息或平台错误原文写入任务报告。
"""

from decimal import Decimal  # 重量回读允许页面补齐小数位。
import json  # 将各列值编码为数组键，避免规格名中的分隔符造成碰撞。

# Playwright 的 evaluate 在同一轮页面脚本中读取控件，避免逐个跨进程读取时混入不同版本的表单。
# 选择器来自影刀属性区和抖店 ecom-g 表单。下拉框的搜索词、占位符均不能作已选值。
_SCAN = r"""
({expected, required, composition, flags, flagScopes, switches, optionalSwitches}) => {
  const visible = e => e && e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden'
  const all = (root, selector) => [...root.querySelectorAll(selector)].filter(visible)
  const clean = t => String(t ?? '').trim().replace(/\s+/g,' ')
  const safe = text => /https?:|token|cookie|password|authorization|签名|密码|[a-z0-9_-]{32,}/i.test(text) ? '敏感控件' : text
  const label = e => safe(clean(e.getAttribute('attr-field-id') || e.getAttribute('aria-label') ||
      e.querySelector('label,.ecom-g-form-item-label,.ecom-g-zform-item-label')?.innerText ||
      e.getAttribute('name') || '未命名控件').replace(/^\*\s*/, '').slice(0,60))
  const issue = new Map(), checked = new Set(), existing = new Set(), unknown = new Set()
  const boxes = new Map()
  const add = (name, e) => {
    if (!visible(e) || !name) return
    if (!boxes.has(name)) boxes.set(name, new Set())
    boxes.get(name).add(e)
  }
  for (const e of all(document,'[attr-field-id]')) add(label(e),e)
  for (const [name,selector] of [['商品标题','#pg-title-input'],['导购短标题','input[dropdownclassname="auto-dropdown-id-导购短标题"]']]) {
    if (!boxes.has(name)) add(name,document.querySelector(selector))
  }
  const wrap = e => e.closest('[attr-field-id]') || e.closest('.ecom-g-form-item,.ecom-g-zform-item') || e
  const must = new Set(required)
  // 部分类目只有字段标题上的星号，没有原生 required 标记。
  for (const e of all(document,'.ecom-g-form-item-label,.ecom-g-zform-item-label,[attr-field-id] > label')) {
    if (/^\s*[*＊]/.test(e.innerText)) {
      const root = wrap(e), name = label(root)
      add(name,root)
      must.add(name)
    }
  }
  for (const e of all(document,'[required],[aria-required="true"],.ecom-g-form-item-required,.ecom-g-zform-item-required')) {
    const root = wrap(e), name = label(root)
    add(name,root)
    must.add(name)
    if (e.matches('input:not([type=radio],[type=checkbox],[type=search],[type=file]),textarea,select') &&
        !clean(e.value) && !e.disabled) issue.set(name,'必填为空')
  }
  for (const e of all(document,'.ecom-g-form-item-explain-error,.ecom-g-zform-item-explain-error,[aria-invalid="true"],input:invalid,select:invalid,textarea:invalid')) {
    if (e.matches('input,textarea,select') || e.getAttribute('aria-invalid')==='true' || clean(e.innerText))
      issue.set(label(wrap(e)),'页面校验错误')
  }
  const read = box => {
    const nodes = selector => box.matches(selector) ? [box] : all(box,selector)
    const choices = nodes('label').filter(l => l.querySelector('input[type=radio],input[type=checkbox]'))
    if (choices.length) return choices.filter(l => l.querySelector('input:checked')).map(l=>clean(l.innerText))
    const picked = nodes('.ecom-g-select-selection-item,[role=checkbox][aria-checked=true],[role=radio][aria-checked=true]')
    if (picked.length) return picked.map(e => clean(e.title || e.innerText))
    // 搜索词即使失焦仍可能只是查询条件。自由文本使用普通输入框回读。
    const fields = nodes('input,textarea,select,[contenteditable=true]')
    return fields.flatMap(e => {
      if (e.tagName==='SELECT') return [...e.selectedOptions].filter(o=>o.value).map(o=>clean(o.textContent))
      if (['radio','checkbox'].includes(e.type)) return e.checked ? [clean(e.value)] : []
      if (['search','file','hidden','button','submit'].includes(e.type) || e.role==='combobox') return []
      if(e.type==='datetime-local') return [clean(e.value.replace('T',' '))]
      return [clean(e.value ?? e.innerText)]
    }).filter(Boolean)
  }
  for (const [name,roots] of boxes) {
    const want = expected[name]?.map(v=>clean(v).replace(/^(\d{4}-\d{2}-\d{2})T/,'$1 ')) || []
    if (roots.size !== 1 && (want.length || must.has(name))) {issue.set(name,'控件不唯一'); continue}
    const box = [...roots][0], got = read(box)
    if (composition[name]) {
      const inputs = all(box,'input:not([type=search],[type=hidden],[type=checkbox],[type=radio],.aurora-input[placeholder="搜索材质"])')
      const pairs = Object.entries(composition[name])
      if (inputs.length !== pairs.length || pairs.some(([fiber,pct]) => {
        const found = inputs.filter(input=>{
          // 名称和百分比常分别在两个子节点，只在同一成分行内关联。
          let row = input.closest('.aurora-dorami-composition-select-selected-row') || input.parentElement
          while (row && box.contains(row) && inputs.filter(i=>row.contains(i)).length===1) {
            if (row.innerText.split(/[%\s]+/).includes(fiber) ||
                all(row,'span,div,label').some(node=>clean(node.innerText)===fiber)) return true
            row = row.parentElement
          }
          return false
        })
        return found.length!==1 || !found[0].value || Number(found[0].value)!==Number(pct)
      })) issue.set(name,'成分或占比不一致')
      else checked.add(name)
    } else if (want.length) {
      // 静态品牌和已确认的运费模板可能没有输入框，限定为独立可见文本。
      const fixed = !got.length && ['品牌','运费模板'].includes(name) &&
        want.every(v=>all(box,'span,div').some(e=>clean(e.innerText)===v))
      const price = name==='市场价' && got.length===1 && want.length===1 && Number(got[0])===Number(want[0])
      const ordered = all(box,'input[type=date]').length>1
      const equal = ordered ? JSON.stringify(got)===JSON.stringify(want) :
        JSON.stringify([...got].sort())===JSON.stringify([...want].sort())
      if (fixed || price || equal ||
          (got.length===1 && got[0]===want.join('，'))) checked.add(name)
      else issue.set(name,got.length ? '与任务值不一致' : '未确认选中值')
    } else if (got.length) existing.add(name)
    else if (must.has(name) && !all(box,'img[src],video[src],.ecom-g-upload-list-item-done').length)
      issue.set(name,'必填值未确认')
    else unknown.add(name)
  }
  for (const name of [...Object.keys(expected),...must,...Object.keys(composition)])
    if (!boxes.has(name)) issue.set(name,'未找到控件')
  // API 的禁用开关不能与网页的自动勾选冲突，不代替商家更改营销或售后承诺。
  for (const [name,desired] of Object.entries(switches)) {
    if (!boxes.has(name)) {
      if (optionalSwitches.includes(name)) unknown.add(name)
      else issue.set(name,'开关未找到')
      continue
    }
    const roots = [...boxes.get(name)]
    const controls = roots.flatMap(e=>all(e,'[role=switch],[role=checkbox],input[type=checkbox]'))
    if (controls.length!==1) {issue.set(name,'开关状态未确认');continue}
    const control = controls[0]
    const state = control.matches('input') ? String(control.checked) : control.getAttribute('aria-checked')
    if (state!==String(desired)) issue.set(name,'开关与任务不一致')
    else {checked.add(name);existing.delete(name);unknown.delete(name)}
  }
  for (const name of flags) {
    const area = flagScopes[name] ? [...(boxes.get(flagScopes[name])||[])] : [document]
    const choices = area.flatMap(root=>all(root,'label,[role=radio],[role=checkbox]')).filter(e=>clean(e.innerText)===name && !e.closest('label label'))
    const states = choices.map(e=>e.querySelector('input:checked') || e.getAttribute('aria-checked')==='true' || e.querySelector('[aria-checked=true]'))
    if (states.length===1 && states[0])
      checked.add(name)
    else issue.set(name,'选中状态未确认')
  }
  for (const name of issue.keys()) {checked.delete(name);existing.delete(name);unknown.delete(name)}
  return {已核对:[...checked].map(safe),页面已有值:[...existing].map(safe),未核实:[...unknown].map(safe),问题:Object.fromEntries([...issue].map(([k,v])=>[safe(k),v]))}
}
"""


def _box(page, label):
    # JSON 字符串转义让包含引号的字段名也只匹配自身。
    return page.locator(f'[attr-field-id={json.dumps(str(label), ensure_ascii=False)}]:visible')


def _toggle(control, wanted, write):
    """平台锁定的选项只允许读取。切换后重新定位，避免使用联动前的旧状态。"""
    def state():
        return control.evaluate("e=>e.matches('input')?e.checked:({true:true,false:false})[e.getAttribute('aria-checked')]")
    if control.count()!=1 or not isinstance(wanted, bool) or state() is None:
        raise ValueError("开关状态无法确认")
    if state()!=wanted and write and control.is_enabled():
        target = control if control.is_visible() else control.locator("xpath=ancestor::label[1]")
        target.click(timeout=4000)
    if state()!=wanted:
        raise ValueError("开关状态不一致")


def _service(page, item, write):
    """用售后项编号或精确名称缩小范围，选项编号优先，禁止选择任意首项。"""
    box = _box(page, item["key"])
    if not box.count():
        box = _box(page, item["label"])
    if box.count()!=1:
        raise ValueError("售后控件缺失或不唯一")
    write = write and not item["locked"]
    check = box.locator('input[type=checkbox],[role=switch]:visible')
    if check.count():
        _toggle(check, item["selected"], write)
        if not item["selected"] or item["option"] is None:
            return
    if not item["selected"] or item["option"] is None:
        raise ValueError("售后勾选状态不明确")
    value = str(item["option"])
    escaped = json.dumps(value, ensure_ascii=False)
    radio = box.locator(f'input[type=radio][value={escaped}]')
    select = box.locator("select:visible")
    if radio.count():
        _toggle(radio, True, write)
    elif select.count():
        if write and select.input_value()!=value and select.is_enabled():
            select.select_option(value=value, timeout=4000)
        if select.input_value()!=value:
            raise ValueError("售后选项编号不一致")
    else:
        def matches():
            picked = box.locator(".ecom-g-select-selection-item:visible")
            if picked.count()!=1:
                return False
            code = picked.get_attribute("data-value")
            return code==value if code else picked.inner_text().strip()==item["text"]
        if write and not matches():
            box.locator(".ecom-g-select-selector:visible").click(timeout=4000)
            page.locator(f'.ecom-g-select-item-option[data-value={escaped}]:visible').click(timeout=4000)
        if not matches():
            raise ValueError("售后选项未确认")


def _weight(page, controls, write):
    box = _box(page, "重量")
    field = box.locator('input:visible:not([type=search])')
    unit = controls["unit"]
    units = box.locator("select:visible")
    picked = box.locator(".ecom-g-select-selection-item:visible")
    if write:
        if units.count():
            units.select_option(label=unit, timeout=4000)
        elif picked.count() and picked.inner_text().strip()!=unit:
            box.locator(".ecom-g-select-selector:visible").click(timeout=4000)
            page.locator(".ecom-g-select-item-option:visible").and_(page.get_by_text(unit, exact=True)).click(timeout=4000)
        field.fill(controls["weight"], timeout=4000)
        field.blur()
    if units.count():
        correct = units.locator("option:checked").text_content().strip()==unit
    elif picked.count():
        correct = picked.inner_text().strip()==unit
    else:
        correct = box.get_by_text(unit, exact=True).count()==1
    if not correct or field.count()!=1 or not field.input_value() or Decimal(field.input_value())!=Decimal(controls["weight"]):
        raise ValueError("重量或单位不一致")


def _previews(box):
    # 已完成条目可能同时带缩略图，优先统计条目，避免重复计数。
    done = box.locator(".ecom-g-upload-list-item-done:visible")
    return done if done.count() else box.locator('video[src]:visible,video:has(source[src]):visible,ul img[src]:visible,ul [style*="background-image"]:visible')


def _size_chart(page, form, write):
    """有编号时只认本店同编号模板。无编号时按 AI 表格中尺码和列名定位。"""
    box = _box(page, "尺码表")
    tid = str(form.get("size_id") or "")
    if tid.isdecimal() and int(tid)>0:
        select = box.locator("select:visible")
        if select.count():
            if write:
                select.select_option(value=tid, timeout=5000)
            if select.input_value()!=tid:
                raise ValueError("尺码模板编号不一致")
            return
        if write:
            box.locator(".ecom-g-select-selector:visible").click(timeout=6000)
            option = page.locator(f'.ecom-g-select-item-option[data-value="{tid}"]:visible')
            form["size_label"] = option.inner_text(timeout=6000).strip()
            option.click(timeout=6000)
        picked = box.locator(".ecom-g-select-selection-item:visible")
        picked.wait_for(timeout=5000)
        code = picked.get_attribute("data-value")
        if (code!=tid if code else not form.get("size_label") or picked.inner_text().strip()!=form["size_label"]):
            raise ValueError("尺码模板选中状态不一致")
        return
    data = form.get("size_data") or {}
    table = data.get("size_table") or data
    records = table.get("config_table") or table.get("configTable")
    if isinstance(records, dict):
        records = [{"size": name, "spec_map": vals} for name, vals in records.items()]
    if not records and isinstance(table.get("config"), dict):
        records = [{"size": name, "spec_map": vals} for name, vals in table["config"].items()]
    if not records and write and form.get("size_path"):
        # 影刀流程 51 只在确认出现尺码图上传入口后提交原图，等待表格完整生成。
        ai = box.locator('[class*="uploadButton"]:visible').or_(box.get_by_role("button", name="AI解析尺码图"))
        if box.locator("tbody tr:visible").count() or ai.count()!=1:
            raise ValueError("尺码图入口不唯一或已有未核对的尺码表")
        with page.expect_file_chooser(timeout=6000) as event:
            ai.click(timeout=5000)
        event.value.set_files(form["size_path"])
        box.locator("tbody tr:visible").first.wait_for(timeout=30000)
        box.locator('[aria-busy=true]:visible,.ecom-g-spin-spinning:visible').first.wait_for(state="hidden", timeout=30000)
        names = [v.strip() for v in box.locator("thead th:visible").all_inner_texts()]
        sizes = {v["name"] for g in form.get("groups",[]) if "尺码" in g["name"] or "鞋码" in g["name"] for v in g["spec_values"]}
        records = []
        for tr in box.locator("tbody tr:visible").all():
            cells = tr.locator("td").evaluate_all("cs=>cs.map(c=>c.querySelector('input')?.value || c.innerText.trim())")
            if len(cells)!=len(names) or len(cells)<2 or not all(cells) or not all(names[1:]):
                raise ValueError("尺码识别结果不完整")
            records.append({"size":cells[0], "spec_map":dict(zip(names[1:],cells[1:]))})
        if not sizes or {r["size"] for r in records}!=sizes:
            raise ValueError("网页识别尺码无法与销售规格一致核对")
        form["size_data"] = {"config_table":records}
        write = False
    if not records or not isinstance(records, list):
        raise ValueError("缺少可核对的尺码模板编号或尺码数据")
    headers = [v.strip() for v in box.locator("thead th:visible").all_inner_texts()]
    rows = box.locator("tbody tr:visible")
    if write:
        # 只补空白行和任务指定的列，不删除店铺模板已有数据。
        for record in records:
            for key in (record.get("spec_map") or record.get("specMap") or {}):
                if key in headers:
                    continue
                add = box.get_by_role("button", name="添加列", exact=True)
                if add.count()!=1:
                    raise ValueError("尺码表缺少可编辑列")
                add.click(timeout=4000)
                editor = box.locator("thead input:visible")
                editor.fill(key, timeout=4000)
                editor.press("Enter", timeout=4000)
                box.locator("thead th").get_by_text(key,exact=True).or_(box.get_by_role("columnheader",name=key,exact=True)).first.wait_for(timeout=4000)
                headers = [v.strip() for v in box.locator("thead th:visible").all_inner_texts()]
        for index in range(rows.count(),len(records)):
            add = box.locator("button:visible").filter(has_text="添加尺码").or_(box.get_by_role("button",name="添加行",exact=True))
            if add.count()!=1:
                raise ValueError("尺码表行数不一致，缺少添加行入口")
            add.click(timeout=4000)
            rows.nth(index).wait_for(timeout=4000)
    if rows.count()!=len(records):
        raise ValueError("尺码表行数不一致")
    seen = set()
    for record in records:
        size = str(record.get("size") or "").strip()
        values = record.get("spec_map") or record.get("specMap")
        def matching_rows():
            return rows.evaluate_all("""(rs,size)=>rs.map((r,i)=>{
              const c=r.querySelector('td')
              return (c?.querySelector('input')?.value ?? c?.innerText.trim())===size ? i : -1
            }).filter(i=>i>=0)""",size)
        indices = matching_rows()
        if write and size and not indices:
            blanks = [r.locator("td").first.locator("input:visible") for r in rows.all()]
            blanks = [e for e in blanks if e.count()==1 and not e.input_value() and e.is_editable()]
            if blanks:
                blanks[0].fill(size,timeout=4000)
                blanks[0].blur()
                indices = matching_rows()
        if len(indices)!=1:
            raise ValueError("尺码表行无法唯一匹配")
        row = rows.nth(indices[0])
        if not size or size in seen or row.count()!=1 or not isinstance(values, dict) or not values:
            raise ValueError("尺码表行无法唯一匹配")
        seen.add(size)
        for key, value in values.items():
            if headers.count(key)!=1 or value is None or not str(value).strip():
                raise ValueError("尺码表列或数值不明确")
            cell = row.locator("td").nth(headers.index(key))
            field = cell.locator("input:visible")
            if write and field.count() and field.is_editable():
                field.fill(str(value), timeout=4000)
                field.blur()
            actual = field.input_value() if field.count() else cell.inner_text().strip()
            if actual!=str(value):
                raise ValueError("尺码表数据不一致")


def _certificate(page, label, record, write):
    """重复的证书编号必须按资质区隔离，日期范围严格按起止顺序比对。"""
    box = _box(page, label)
    if box.count()!=1:
        raise ValueError("无法唯一匹配资质区")
    for key, raw in record.items():
        values = raw if isinstance(raw, list) else [raw]
        fields = box.locator(f'[attr-field-id={json.dumps(key,ensure_ascii=False)}] input:visible')
        if not fields.count():
            fields = box.get_by_label(key, exact=True)
        if fields.count()!=len(values):
            raise ValueError("资质字段数量与任务不符")
        for entry, value in zip(fields.all(), values, strict=True):
            if write and entry.is_editable():
                entry.fill(value, timeout=4000)
                entry.blur()
            if entry.input_value()!=value:
                raise ValueError("资质字段回读不一致")


def _verify_controls(page, form, audit):
    controls = form.get("controls") or {}
    def verify(label, action):
        try:
            action()
        except Exception:
            audit["问题"][label] = "提交前状态未确认"
        else:
            for key in ("页面已有值", "未核实"):
                if label in audit[key]:
                    audit[key].remove(label)
            if label not in audit["已核对"]:
                audit["已核对"].append(label)
    if form.get("freight_id"):
        # 联动刷新可能在同名模板之间切换，若控件保留真实编号则同时核对。
        box = _box(page, "运费模板")
        selected = box.locator("select:visible, .ecom-g-select-selection-item[data-value]:visible")
        if selected.count():
            if selected.count()!=1 or selected.evaluate("e=>e.dataset.value ?? e.value")!=str(form["freight_id"]):
                audit["问题"]["运费模板"] = "模板编号不一致"
    for label in form.get("unavailable_services", []):
        if label not in audit["未核实"]:
            audit["未核实"].append(label)
    for label, record in controls.get("certificates", {}).items():
        verify(label, lambda: _certificate(page, label, record, False))
    if form.get("size_required"):
        verify("尺码表", lambda: _size_chart(page, form, False))
    if controls.get("weight"):
        verify("重量", lambda: _weight(page, controls, False))
    for item in controls.get("services", []):
        if item.get("unlisted") and item["label"] in form.get("unavailable_services",[]) and not (
                _box(page,item["key"]).count() or _box(page,item["label"]).count()):
            continue
        verify(item["label"], lambda: _service(page, item, False))
    for label, count in form.get("media_counts", {}).items():
        box = _box(page, label)
        previews = box.locator('ul img[src]:visible, ul [style*="background-image"]:visible')
        if label=="商品详情":
            previews = previews.or_(box.locator('[class*="previewInstanceImgSortableList"] [class*="previewInstanceImgSortableItem"]:visible').filter(has=page.locator("img[src]")))
        if box.count()!=1 or previews.count()!=count:
            audit["问题"][label] = "提交前图片数量不一致"
        else:
            verify(label, lambda: None)
    for label, paths in controls.get("media", {}).items():
        box = _box(page, label)
        if box.count()!=1 or _previews(box).count()!=len(paths) or box.locator(".ecom-g-upload-list-item-error:visible,.ecom-g-upload-list-item-uploading:visible").count():
            audit["问题"][label] = "素材数量或上传状态异常"
        else:
            verify(label, lambda: None)


def _validate_form(page, form):
    """只核对本次任务带入的值和实际必填控件，未指定的可选项不擅自覆盖。"""
    expected = {key: values for key, values in form.get("properties", {}).items() if values}
    expected.update((form.get("controls") or {}).get("fields", {}))
    for label, key in (("商品标题", "title"), ("导购短标题", "short"), ("运费模板", "freight")):
        if form.get(key):
            expected[label] = [form[key]]
    result = page.evaluate(_SCAN, dict(expected=expected, required=form.get("required", []),
                                       composition=form.get("composition", {}), flags=form.get("flags", []),
                                       flagScopes=form.get("flag_scopes", {}), switches=form.get("switches", {}),
                                       optionalSwitches=form.get("optional_switches", [])))
    # 保留同一个字典引用，异常时编排层也能将完整的问题清单写入本轮报告。
    audit = form.setdefault("audit", {})
    audit.clear()
    audit.update(result)
    # Aurora 将已选行挂在 body，收起后 DOM 中只有摘要。只读展开当前控件，关闭后继续终检。
    for label, values in form.get("composition", {}).items():
        if audit["问题"].get(label)!="成分或占比不一致":
            continue
        box = _box(page,label)
        trigger = box.locator(".aurora-select:visible")
        if trigger.count()!=1 or box.locator(".aurora-dorami-composition-select-selected-row:visible").count():
            continue
        search = page.locator('input.aurora-input[placeholder="搜索材质"]:visible')
        if search.count():
            continue
        trigger.click(timeout=4000)
        try:
            search.wait_for(timeout=4000)
            rows = page.locator(".aurora-dorami-composition-select-selected-row:visible")
            rows.first.wait_for(timeout=4000)
            if rows.count()!=len(values):
                continue
            for fiber, pct in values.items():
                entry = rows.filter(has=page.get_by_text(fiber, exact=True)).locator("input:visible:not([type=search],[type=checkbox])")
                if entry.count()!=1 or not entry.input_value() or Decimal(entry.input_value())!=Decimal(str(pct)):
                    break
            else:
                del audit["问题"][label]
                audit["已核对"].append(label)
        finally:
            page.keyboard.press("Escape")
            if search.count():
                box.click(position={"x":2,"y":2}, timeout=4000)
            search.wait_for(state="hidden",timeout=4000)
    _verify_controls(page, form, audit)
    if form.get("skus"):
        if form.get("fullscreen"):
            _box(page,"价格与库存").get_by_text("全屏",exact=True).click(timeout=4000)
            page.locator("td.attr-column-field_price input:visible").first.wait_for(timeout=4000)
        try:
            _verify_sku_table(page, form, audit)
        finally:
            if form.get("fullscreen"):
                page.get_by_text("退出全屏",exact=True).click(timeout=4000)
    # 专项复核可能推翻通用控件的初步结论，报告中每个控件只保留最终状态。
    if audit["问题"]:
        for key in ("已核对", "页面已有值", "未核实"):
            audit[key] = [label for label in audit[key] if label not in audit["问题"]]
        errors = [f"{name}（{reason}）" for name, reason in audit["问题"].items()]
        raise ValueError(f"网页核对未通过，共 {len(errors)} 项：" + "、".join(errors[:8]))



# 普通表格按 HTML 的 rowSpan 还原被上方单元格覆盖的值，绝不沿用上一条虚拟行的缓存。
_ROW_INFO = r"""(rows,width)=>rows.map((row,index)=>{
  const values = Array.from({length:width},(_,i)=>{
    const selector = 'td.attr-column-field_spec_'+i
    let current=row, distance=0
    while(current){
      const cell=current.querySelector(selector)
      if(cell) return cell.rowSpan>distance ? cell.innerText.trim() : null
      current=current.previousElementSibling
      distance++
    }
    return null
  })
  const status = row.querySelectorAll('td.attr-column-field_status [role=switch],td.attr-column-field_status input[type=checkbox],td.attr-column-field_is_show [role=switch]')
  const state = status.length===1 ? (status[0].matches('input') ? String(status[0].checked) : status[0].getAttribute('aria-checked')) : null
  return [values,state,index]
})"""


def _picture_token(page, name, row=None):
    """只读对应规格的预览来源，在任务内比较，地址不进入日志和报告。"""
    if row is None:
        candidates = page.locator('[class*="skuValue"] span.ecom-g-input-group:visible,[class*="cascader-picker-show-search"]:visible')
        matches = candidates.evaluate_all("""(nodes,name)=>nodes.map((node,i)=>
          [...node.querySelectorAll('input')].some(e=>e.value===name) || node.innerText.trim()===name ? i:-1
        ).filter(i=>i>=0)""",name)
        if len(matches)!=1:
            return None
        roots = candidates.nth(matches[0]).locator("xpath=following-sibling::*[1]")
    else:
        roots = row.locator('[class*="specPic"],td.attr-column-field_sku_pic,td.attr-column-field_pic')
    return roots.evaluate_all("""roots=>{
      const images=new Set(roots.flatMap(e=>[e,...e.querySelectorAll('img,[style*="background-image"]')]))
      const urls=[...images].filter(e=>e.getClientRects().length).map(e=>
        e.tagName==='IMG' ? e.getAttribute('src') : e.style.backgroundImage).filter(v=>v && v!=='none')
      return urls.length===1 ? urls[0] : null
    }""")


def _verify_sku_table(page, form, audit):
    """滚动读取每一页最终绑定的规格、价格、库存和编码，只返回不一致的列名。"""
    rows = page.locator("tr.ecom-g-table-row.row-vertical-top:visible")
    holder = page.locator(".ecom-g-table-tbody-virtual-holder:visible").filter(has=rows)
    width = len(form["skus"][0].get("axes") or [None])
    expected = {json.dumps(sku.get("axes") or [sku["name"]], ensure_ascii=False, separators=(",", ":")): [str(sku[key]) for key in ("price", "stock", "code", "barcode") if key!="barcode" or sku.get(key)] for sku in form["skus"]}
    pictures = {tuple(sku.get("axes") or [sku["name"]]): sku for sku in form["skus"] if sku.get("_spec_path")}
    seen = set()
    row_keys = {}
    issues = audit["问题"]
    virtual = holder.count() == 1
    if virtual:
        holder.evaluate("e=>e.scrollTop=0")
    # 按 SKU 数限制最大滚动次数。重复行只有虚拟表格的相邻视口重叠时允许。
    for _ in range(len(expected) + len(form.get("excluded_combos", ())) + 1):
        if virtual:
            page.wait_for_timeout(180)
        checks = rows.evaluate_all(r"""(rows, {expected,width}) => (""" + _ROW_INFO + r""")(rows,width).map(([combo,state,i]) => {
          const row = rows[i], name = JSON.stringify(combo)
          if(state==='false' && !expected[name]) return [name,[],null,'off']
          const values = expected[name]
          if (!Array.isArray(values) || state==='false') return [null,[],null,null]
          const errors = ['price','stock_info','code','barcode'].slice(0,values.length).map((key,index)=>{
            const fields = [...row.querySelectorAll('td.attr-column-field_'+key+' input')].filter(e=>e.getClientRects().length)
            if (fields.length!==1) return true
            const actual = fields[0].value
            return index>=2 ? actual!==values[index] : !actual.trim() || Number(actual)!==Number(values[index])
          })
          return [name,errors,row.dataset.rowKey,null]
        })""", dict(expected=expected, width=width))
        viewport = set()
        for index, (name, errors, key, status) in enumerate(checks):
            if status=="off":
                if tuple(json.loads(name)) not in form.get("excluded_combos", set()):
                    issues["销售规格"] = "存在未经核对的停用行"
                continue
            if name and pictures:
                combo = tuple(json.loads(name))
                sku = pictures.get(combo)
                if sku:
                    target = None if sku.get("_shared_picture") else rows.nth(index)
                    token = _picture_token(page, combo[0], target)
                    if not token or token!=sku.get("_picture_token"):
                        issues["规格图"] = "预览缺失或与上传后不一致"
            # 只有同一行键跨视口重叠才算同一条记录，避免相同规格的重复行漏检。
            if (not name or name in viewport or (not virtual and name in seen)
                    or (virtual and (not key or row_keys.setdefault(key,name)!=name))):
                issues["销售规格"] = "存在未匹配或重复的价格行"
                continue
            viewport.add(name)
            if virtual and len(row_keys)>len(expected):
                issues["销售规格"] = "存在未匹配或重复的价格行"
                continue
            seen.add(name)
            for column, bad in zip(("价格", "库存", "商家编码", "条码"), errors):
                if bad:
                    issues["SKU" + column] = "提交前回读不一致"
        if not virtual or holder.evaluate("e=>e.scrollTop+e.clientHeight>=e.scrollHeight-1"):
            break
        holder.evaluate("e=>e.scrollTop+=Math.max(1,e.clientHeight*0.75)")
    else:
        issues["销售规格"] = "虚拟价格表未滚动到底"
    if seen != expected.keys() or len(expected) != len(form["skus"]):
        issues["销售规格"] = "价格行与任务数量不一致"
    audit["已读取SKU行数"] = len(seen)
