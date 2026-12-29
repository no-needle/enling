"""用本地模拟页面核对影刀类目申请流程，测试不会向抖店提交数据。"""
import os  # 显式启用统一 CDP 浏览器测试，普通单测环境无需安装 Chrome。

import pytest  # 参数化覆盖两版确认按钮及可选的二次确认。

from applications.doudian_publish.src import _browser_publish as web


def test_web_timeout_names_step_without_session():
    def fail():
        raise TimeoutError("secret")

    with pytest.raises(ValueError, match="^选择推荐类目超时$"):
        web._step("选择推荐类目", fail)


@pytest.fixture
def page():
    if os.getenv("TEST_DOUDIAN_CDP") != "1":
        pytest.skip("设置 TEST_DOUDIAN_CDP=1 启用本地网页测试")
    from playwright.sync_api import sync_playwright  # 仅在统一浏览器的新空白标签中渲染测试 DOM。
    from taskhub_core.defaults import resolve_cdp_url

    with sync_playwright() as engine:
        browser = engine.chromium.connect_over_cdp(resolve_cdp_url())
        tab = browser.contexts[0].new_page()
        try:
            yield tab
        finally:
            tab.close()


@pytest.mark.parametrize("button", ["申请", "确认"])
def test_web_category_appeal(page, button):
    page.set_content("""
        <div id="current" class="styles_itemSelected__test">母婴用品 > 喂养用品 > 其他喂养用品</div>
        <button onclick="appeal.hidden=false">更多推荐</button>
        <button id="appeal" hidden onclick="panel.hidden=false">发起申请</button>
        <div id="panel" hidden>
          <div class="treeSelectContent">
            <input class="searchInput">
            <div class="resultItem" onclick="document.title='选错类目'">其他 > 喂养用品 > 喂养勺</div>
            <div class="resultItem" onclick="document.title='已选择'">母婴用品＞喂养用品＞喂养勺</div>
          </div>
          <button onclick="panel.hidden=true; if(this.innerText==='申请') check.hidden=false; else finish()">BUTTON</button>
        </div>
        <div role="dialog"><div id="check" hidden class="ecom-g-modal-confirm-btns">申请类目需经平台审核
          <button class="ecom-g-btn-primary" onclick="check.hidden=true;finish()">确认</button>
        </div></div>
        <script>function finish(){current.textContent='母婴用品 > 喂养用品 > 喂养勺'}</script>
    """.replace("BUTTON", button))
    web._select_web_category(page, dict(first_cname="母婴用品", second_cname="喂养用品", third_cname="喂养勺"))
    assert page.title() == "已选择"
    assert page.locator("input").input_value() == "喂养勺"
    assert page.locator("#check").is_hidden()


def test_web_category_direct_and_custom_name(page):
    page.set_content("""
        <div onclick="this.className='itemSelected'">个人护理 > 安睡裤/安心裤</div>
        <button onclick="document.title='误申请'">发起申请</button>
        <div attr-field-id="产品名称"><div class="ecom-g-select-selector"><input type="search"></div></div>
    """)
    web._select_web_category(page, dict(first_cname="个人护理", second_cname="安睡裤/安心裤"))
    assert page.title() == ""
    assert web._field(page, "产品名称", ["测试品"])
    assert page.locator("input").input_value() == "测试品"


def test_no_appeal_for_wrong_path(page):
    page.set_content("""
        <button onclick="panel.hidden=false">发起申请</button>
        <div id="panel" hidden>
          <div class="treeSelectContent">
            <input class="searchInput">
            <div class="resultItem" onclick="document.title='误选'">其他 > 喂养勺</div>
          </div>
          <button onclick="document.title='误申请'">申请</button>
        </div>
    """)
    with pytest.raises(ValueError, match="匹配申请类目 母婴用品 > 喂养勺超时"):
        web._select_web_category(page, dict(first_cname="母婴用品", second_cname="喂养勺"))
    assert page.title() == ""


@pytest.mark.parametrize("offset", [0, 1])
def test_web_image_slots_shrink_in_order(page, tmp_path, offset):
    # 复现页面每传一张图就移除对应按钮的行为，核对实际槽位和文件顺序。
    page.set_content("""
        <div id="pictures"><ul></ul></div>
        <script>
          function preview(name) {
            const img = new Image(20, 20)
            img.src = 'data:image/gif;base64,R0lGODlhAQABAAD/ACwAAAAAAQABAAACADs='
            img.alt = name
            return img
          }
          const list = document.querySelector('ul')
          for(let i=0;i<5;i++){
            const label = document.createElement('label')
            label.textContent = i ? '上传辅助图' : '上传主图'
            const input = document.createElement('input')
            input.type = 'file'
            input.hidden = true
            input.onchange = () => label.replaceWith(preview(input.files[0].name))
            label.append(input)
            list.append(label)
          }
        </script>
    """)
    if offset:
        page.evaluate("document.querySelector('label').replaceWith(preview('0.png'))")
    paths = [tmp_path / f"{i}.png" for i in range(offset, 5)]
    for path in paths:
        path.write_bytes(b"fixture")
    web._upload(page, "#pictures", "ul label:visible", None, paths, offset=offset)
    assert page.locator("ul img").evaluate_all("imgs=>imgs.map(i=>i.alt)") == [f"{i}.png" for i in range(5)]


def test_web_error_hides_credentials():
    assert "secret" not in web._safe_reason("失败 https://test.invalid/?token=secret")


def test_category_refresh_and_late_required_fields(page):
    # 推荐回刷一次，模拟影刀选择后前端重建标品区。只有回读到任务值才可进入编辑页。
    page.set_content("""
      <div id="old">母婴用品 > 喂养用品 > 其他喂养用品</div>
      <div id="target" class="itemSelected" onclick="old.className='';this.className='itemSelected'">
        母婴用品 > 喂养用品 > 喂养勺
      </div>
      <div attr-field-id="category_properties" id="fields" hidden>
        <div attr-field-id="品牌">*品牌<span>哇爱</span><div class="ecom-g-select-selector"></div></div>
        <div attr-field-id="产品名称">*产品名称<input></div>
      </div>
      <script>
        setTimeout(()=>{target.className='';old.className='itemSelected'},120)
        setTimeout(()=>{fields.hidden=false},500)
      </script>
    """)
    form = dict(category=dict(first_cname="母婴用品", second_cname="喂养用品", third_cname="喂养勺"),
                properties={"品牌": ["哇爱"], "产品名称": ["米糊瓶辅食勺"]})
    web._confirm_web_category(page, form)
    assert page.locator("#target.itemSelected").count() == 1
    assert page.locator("input").input_value() == "米糊瓶辅食勺"
    del form["properties"]["产品名称"]
    with pytest.raises(ValueError, match="产品名称"):
        web._confirm_web_category(page, form)


def test_editor_category_must_match_full_path(page):
    page.set_content("""
        <div attr-field-id="商品类目">*商品类目 母婴用品 > 喂养用品 > 其他喂养用品 修改</div>
        <div>母婴用品 > 喂养用品 > 喂养勺</div>
    """)
    category = dict(first_cname="母婴用品", second_cname="喂养用品", third_cname="喂养勺")
    with pytest.raises(ValueError, match="编辑页类目不符"):
        web._check_editor_category(page, category, timeout_ms=750)
    page.locator("[attr-field-id]").evaluate("el=>el.innerText='商品类目 母婴用品 > 喂养用品 > 喂养勺 修改'")
    web._check_editor_category(page, category)


def test_editor_category_waits_for_generated_path(page):
    # 发布按钮先出现，旧推荐仍在，随后网页重建当前类目节点。
    page.set_content("""
        <button>发布商品</button><div class="itemSelected">母婴用品 > 喂养用品 > 喂养勺</div>
        <div attr-field-id="商品类目">商品类目</div>
        <script>setTimeout(() => document.querySelector('[attr-field-id]').innerHTML =
          '<span class="style_currentCategory__abc">母婴用品 > 喂养用品 > 喂养勺</span> 修改 帮助', 500)</script>
    """)
    web._check_editor_category(page, dict(first_cname="母婴用品", second_cname="喂养用品", third_cname="喂养勺"))


def test_editor_category_ignores_recommendations(page):
    page.set_content('<div class="itemSelected">母婴用品 > 喂养勺</div>')
    with pytest.raises(ValueError, match="未读取到.*母婴用品"):
        web._check_editor_category(page, dict(first_cname="母婴用品", second_cname="喂养勺"), timeout_ms=300)


def test_new_details_replace_prefill_in_sortable_list(page, tmp_path):
    # 对齐编辑页结构，上传按钮和拖拽预览不在同一个列表里。
    page.set_content("""
        <section attr-field-id="商品详情">
          <img id="help">
          <div class="styles_previewInstanceImgSortableList__abc"></div>
          <ul><div class="ecom-g-btn" onclick="document.querySelector('input').click()">上传图片</div></ul>
          <input hidden type="file" onchange="add(this.files[0].name);this.value=''">
        </section>
        <script>
          function add(name){
            const item=document.createElement('div')
            item.className='styles_previewInstanceImgSortableItem__abc'
            item.innerHTML='<img width="50" height="50"><i class="styles_iconDelete__abc">删除</i>'
            item.querySelector('img').src='data:,test'
            item.querySelector('img').alt=name
            item.querySelector('i').onclick=()=>item.remove()
            document.querySelector('section div').append(item)
          }
          add('默认图')
        </script>
    """)
    paths = [tmp_path / f"{i}.png" for i in range(16)]
    for path in paths:
        path.write_bytes(b"fixture")
    web._upload_new_details(page, paths)
    assert page.locator("img[alt]").evaluate_all("imgs=>imgs.map(i=>i.alt)") == [p.name for p in paths]
    assert page.locator("#help").count() == 1


def test_sales_group_ignores_same_named_product_attribute(page):
    # 30 号机商品属性里已显示颜色分类，但销售规格仍为 0/3。
    page.set_content("""
      <span>颜色分类</span><div attr-field-id="商品规格">
      <button onclick="menu.hidden=false">添加规格类型（0/3）</button>
      <div data-guide="goods-spec-detail"></div></div>
      <div id="menu" hidden><div role="option" onclick="choose()">颜色分类</div></div>
      <script>function choose(){
        menu.hidden=true
        document.querySelector('[data-guide]').innerHTML='<div><span>颜色分类</span><div class="cascader-picker-show-search"><input></div></div>'
      }</script>
    """)
    web._sales_group(page, "颜色分类").fill("测试")
    assert page.locator("input").input_value() == "测试"


def test_shadowbot_sales_group_scopes_new_input(page):
    """模拟影刀 XML 里的标题块、已有规格和普通新增框，不能改到相邻尺码组。"""
    page.set_content("""
    <div attr-field-id="商品规格">
      <div><div class="style_skuNameBox__a"><span title="颜色分类">颜色…</span></div>
        <div class="style_skuValueBox__a"><input placeholder="请输入规格" value="已有">
          <div class="style_skuValueInput__a style_forCreate__a"><span class="ecom-g-input-group"><input id="color"></span></div>
        </div>
      </div>
      <div><div class="style_skuNameBox__b">尺码</div><input placeholder="请输入规格"></div>
    </div>""")
    web._sales_group(page, "颜色分类").fill("浅绿")
    assert page.locator("#color").input_value() == "浅绿"
    assert page.locator("input").first.input_value() == "已有"
    assert page.locator("input").last.input_value() == ""


def test_ambiguous_sales_group_is_not_overwritten(page):
    page.set_content("""<div attr-field-id="商品规格"><div><span>颜色分类</span>
        <input placeholder="请输入规格"><input placeholder="请输入规格"></div></div>""")
    with pytest.raises(ValueError, match="唯一空白"):
        web._sales_group(page, "颜色分类")


@pytest.mark.parametrize("middle,leaf", [("喂养用品", "奶粉盒"), ("孕产妇用品", "哺乳喂养配件")])
def test_category_icons_preserve_levels(page, middle, leaf):
    """实机结果的箭头只有图标，没有可供正则匹配的文本。"""
    page.set_content(f"""
      <button onclick="panel.hidden=false">发起申请</button>
      <div id="panel" hidden><div class="treeSelectContent">
        <input class="searchInput">
        <div class="style_resultItem__a" onclick="document.title='误选'"><span>母婴</span><span class="sp-icon-parcel"></span><span>用品{middle}</span><span class="sp-icon-parcel"></span><span>{leaf}</span></div>
        <div class="style_resultItem__b" onclick="document.title='正确'"><span>母婴用品</span><span class="ecom-g-sp-icon sp-icon-parcel"></span><span>{middle}</span><span class="sp-icon-parcel"></span><span class="style_active">{leaf}</span></div>
      </div><button onclick="panel.hidden=true;chosen.hidden=false">确认</button></div>
      <div id="chosen" hidden class="itemSelected">母婴用品 > {middle} > {leaf}</div>
    """)
    assert web._select_web_category(page, dict(first_cname="母婴用品", second_cname=middle, third_cname=leaf))
    assert page.title() == "正确"


@pytest.mark.parametrize("standard", [True, False])
def test_material_standard_or_create(page, standard):
    """优先标准值，只有材质下拉框明确允许新建时才使用任务原文。"""
    page.set_content("""
      <div attr-field-id="材质"><div class="ecom-g-select-selector" onclick="menu.hidden=false">
        <input type="search"><span id="selected"></span></div></div>
      <div id="menu" hidden class="ecom-g-select-dropdown auto-dropdown-id-材质">
        <span class="newSKU" onclick="editor.hidden=false">+新建材质</span>
        <div class="addSKUNameEditWrapper" id="editor" hidden>
          <input class="skuNameInput" id="custom">
          <img alt="确认" onclick="selected.textContent=custom.value;menu.hidden=true">
        </div>
      </div>
    """)
    if standard:
        page.locator("#menu").evaluate("""node => node.insertAdjacentHTML('beforeend',
            '<div class="ecom-g-select-item-option" onclick="selected.textContent=this.textContent;menu.hidden=true">聚乙烯</div>')""")
    else:
        page.locator("#menu").evaluate("""node => node.insertAdjacentHTML('beforeend','<div class="ecom-g-empty-description">暂无数据</div>')""")
    assert web._field(page, "材质", ["聚乙烯"])
    assert page.locator("#selected").inner_text() == "聚乙烯"
    assert page.locator("#custom").input_value() == ("" if standard else "聚乙烯")

@pytest.mark.parametrize("existing", [True, False])
def test_sales_type_empty_selector(page, existing):
    # 复现口水巾网页。新增组后只有空下拉框，类型需要在浮层底部创建。
    page.set_content("""
    <div attr-field-id="商品规格"><button onclick="slot.hidden=false">添加规格类型</button>
    <div id="slot"><div class="skuNameBox">
    <div class="ecom-g-select-selector" onclick="popup.hidden=false"><span class="ecom-g-select-selection-placeholder">请选择</span></div>
    </div><div class="forCreate" hidden><input></div></div></div>
    <div class="ecom-g-select-dropdown" id="popup" hidden>暂无数据
    <button onclick="editor.hidden=false">创建类型</button>
    <div id="editor" class="popupFooter" hidden><input placeholder="请输入规格类型">
    <span alt="确认" onclick="popup.hidden=true;document.querySelector('.skuNameBox').textContent=editor.firstChild.value;document.querySelector('.forCreate').hidden=false">确认</span></div></div>
    """)
    page.evaluate("hidden=>{slot.hidden=hidden}", not existing)
    web._sales_group(page, "颜色分类").fill("小企鹅【40片装】")
    assert page.locator(".forCreate input").input_value() == "小企鹅【40片装】"


def test_virtual_sku_rows(page):
    # 复现抖店只挂载视口附近行的行为，并逆序传入任务，防止按行号错写。
    page.set_content("""
    <div attr-field-id="商品规格"><span>颜色分类</span><div class="forCreate"><input></div></div>
    <div class="ecom-g-table-tbody-virtual-holder" style="height:120px;overflow:hidden">
      <div style="height:600px"><table style="position:sticky;top:0"></table></div>
    </div><script>
    const holder=document.querySelector('.ecom-g-table-tbody-virtual-holder'), saved={}
    holder.onscroll=()=>{
      const i=Math.floor(holder.scrollTop/40)
      document.querySelector('table').innerHTML=Array.from({length:3},(_,j)=>
        '<tr class="ecom-g-table-row row-vertical-top" data-row-key="'+(i+j)+'"><td class="attr-column-field_spec_0">规格'+(i+j)+'</td>'+
        ['price','stock_info','code'].map(k=>'<td class="attr-column-field_'+k+'"><input></td>').join('')+'</tr>').join('')
    }
    holder.onscroll()
    document.onchange=e=>{saved[e.target.closest('tr').dataset.rowKey+e.target.parentNode.className]=e.target.value}
    </script>""")
    skus = [dict(name=f"规格{i}", price=i+1, stock=100+i, code=f"C{i}") for i in reversed(range(15))]
    web._fill_skus(page, {"groups": [{"name": "颜色分类", "spec_values": []}], "skus": skus})
    assert page.evaluate("Object.keys(saved).length") == 45
    assert page.evaluate("saved['14attr-column-field_code']") == "C14"
    assert all(page.evaluate("k=>saved[k]", f"{i}attr-column-field_{col}") == str(value)
               for i in range(15) for col, value in (("price", i+1), ("stock_info", 100+i), ("code", f"C{i}")))
    with pytest.raises(ValueError, match="价格表与任务不一致"):
        web._fill_skus(page, {"groups": [{"name": "颜色分类", "spec_values": []}], "skus": skus[:-1]})

def test_web_audit_blocks_before_reservation(page, tmp_path):
    """模拟联动清空、缺少控件和平台校验错误，确保失败发生在占位之前。"""
    page.set_content("""
      <input id="pg-title-input" value="测试商品">
      <div attr-field-id="品牌"><input value="错值"></div>
      <div attr-field-id="运费模板"><span class="ecom-g-select-selection-item">包邮</span></div>
      <div attr-field-id="重量"><input required></div>
      <div attr-field-id="库存"><span class="ecom-g-form-item-explain-error">库存错误 token=secret</span></div>
      <div hidden attr-field-id="隐藏属性"><input required></div>
      <div attr-field-id="包装"><input disabled value="默认包装"></div>
      <button>发布商品</button>
    """)
    form = {"title": "测试商品", "freight": "包邮", "properties": {"品牌": ["测试"], "型号": ["甲"]},
            "audit": {}, "reserve": lambda: pytest.fail("校验失败不得占位")}
    receipt = tmp_path / "receipt"
    with pytest.raises(ValueError, match="未通过"):
        web._submit_page(page, "测试店", receipt, form)
    assert not receipt.exists()
    audit = form["audit"]
    assert {"品牌", "型号", "重量", "库存"} <= set(audit["问题"])
    assert "隐藏属性" not in str(audit) and "secret" not in str(audit)
    assert "包装" in audit["页面已有值"]
    assert "商品标题" in audit["已核对"]


def test_web_audit_checks_selected_values_and_required_groups(page):
    """搜索框残留文字不能代替选择，多选还要拦截多余的默认项。"""
    page.set_content("""
      <div attr-field-id="颜色"><label><input type="checkbox" checked>红</label>
        <label><input type="checkbox" checked>蓝</label></div>
      <div attr-field-id="款式"><input type="search" value="短款"></div>
      <div attr-field-id="季节"><label><input type="radio" name="a" required>春</label>
        <label><input type="radio" name="a" required checked>夏</label></div>
      <div attr-field-id="说明"><textarea></textarea></div>
      <div attr-field-id="型号"><select><option>甲</option><option>乙</option></select></div>
    """)
    assert web._field(page, "说明", ["中文说明"])
    assert web._field(page, "型号", ["乙"])
    assert web._field(page, "季节", ["春"])
    form = {"properties": {"颜色": ["红"], "款式": ["短款"], "季节": ["春"],
                           "说明": ["中文说明"], "型号": ["乙"]}, "audit": {}}
    with pytest.raises(ValueError):
        web._validate_form(page, form)
    assert set(form["audit"]["问题"]) == {"颜色", "款式"}
    assert web._field(page, "颜色", ["红"])
    page.locator('[attr-field-id="款式"]').evaluate(
        """e=>e.innerHTML='<span class="ecom-g-select-selection-item">短款</span>'""")
    web._validate_form(page, form)
    assert not form["audit"]["问题"]


def test_web_freight_lookup_by_id_and_ratio(page):
    """模板按已核对的编号定位，成分控件按名称绑定到同一行的百分比。"""
    page.set_content("""
      <div attr-field-id="运费模板"><div class="ecom-g-select-selector">选择</div></div>
      <div class="ecom-g-select-item-option" data-value="543" onclick="document.querySelector('.ecom-g-select-selector').textContent=this.textContent">实际模板</div>
      <div attr-field-id="面料材质"><div><span>棉</span><input type="number">%</div>
        <div><span>麻</span><input type="number">%</div></div>
    """)
    form = {"freight": "", "freight_id": "543", "audit": {}, "properties": {},
            "composition": {"面料材质": {"棉": "70", "麻": "30"}}}
    web._fill_freight(page, form)
    assert form["freight"] == "实际模板"
    web._fill_composition(page, "面料材质", form["composition"]["面料材质"])
    web._validate_form(page, form)
    page.locator('input').first.fill("80")
    with pytest.raises(ValueError, match="面料材质"):
        web._validate_form(page, form)


def test_web_audit_after_linkage(page):
    """填写 SKU 后模拟其他控件联动重置，复核时不能把空库存视为零。"""
    page.set_content("""
      <div attr-field-id="是否进口"><label>*是否进口</label><input></div>
      <div attr-field-id="联盟推广计划"><button role="switch" aria-checked="true">推广</button></div>
      <label><input type="radio" checked>现货</label>
      <table><tr class="ecom-g-table-row row-vertical-top">
        <td class="attr-column-field_spec_0">红</td>
        <td class="attr-column-field_price"><input value="19.90"></td>
        <td class="attr-column-field_stock_info"><input value="0"></td>
        <td class="attr-column-field_code"><input value="001"></td>
      </tr></table>
    """)
    form = {"flags": ["现货"], "switches": {"联盟推广计划": False},
            "skus": [{"name": "红", "price": 19.9, "stock": 0, "code": "001"}]}
    with pytest.raises(ValueError):
        web._validate_form(page, form)
    assert set(form["audit"]["问题"]) == {"是否进口", "联盟推广计划"}
    page.locator('[attr-field-id="是否进口"] input').fill("否")
    page.locator('[role=switch]').evaluate("e=>e.setAttribute('aria-checked','false')")
    web._validate_form(page, form)
    page.locator(".attr-column-field_stock_info input").fill("")
    page.locator(".attr-column-field_code input").fill("1")
    with pytest.raises(ValueError):
        web._validate_form(page, form)
    assert set(form["audit"]["问题"]) == {"SKU库存", "SKU商家编码"}


def test_web_matrix_reordered(page, monkeypatch):
    """同色不同尺码按两列定位，故意倒序渲染并在填写后改动一行。"""
    from applications.doudian_publish.src.pipeline import _web_matrix

    body = {"data": {"model": {"spec_detail": {"additions": {"support_diy": True, "support_default": False}}}}}
    product = {"规格参数名": ["款式", "尺码"], "规格模板_list": {
        "甲": {"规格参数1-选择": "红-白", "规格参数2-选择": "S"},
        "乙": {"规格参数1-选择": "红-白", "规格参数2-选择": "M"}}}
    skus = [dict(name=name, price=i+10, stock=i, code=f"00{i}") for i,name in enumerate(("甲", "乙"))]
    _, groups, ids, mapped = _web_matrix(body, product, skus)
    assert ids[0][0]==ids[1][0] and ids[0][1]!=ids[1][1]
    form = dict(groups=groups, skus=mapped)
    monkeypatch.setattr(web, "_sales_group", lambda *args: None)
    page.set_content("<table>"+"".join(f"""
      <tr class="ecom-g-table-row row-vertical-top">
      <td class="attr-column-field_spec_0">红-白</td><td class="attr-column-field_spec_1">{size}</td>
      <td class="attr-column-field_price"><input></td><td class="attr-column-field_stock_info"><input></td>
      <td class="attr-column-field_code"><input></td></tr>""" for size in ("M","S"))+"</table>")
    web._fill_skus(page, form)
    web._validate_form(page, form)
    field = page.locator(".attr-column-field_code input").first
    assert field.input_value()=="001"
    field.fill("000")
    with pytest.raises(ValueError, match="商家编码"):
        web._validate_form(page, form)
    product["规格模板_list"]["乙"]["规格参数2-选择"]="S"
    with pytest.raises(ValueError, match="组合重复"):
        _web_matrix(body, product, skus)


def test_web_controls_round_trip(page, tmp_path):
    """模拟隐藏文件选择器、页面联动和平台锁定的售后承诺，无网络上传。"""
    from applications.doudian_publish.src.pipeline import _web_controls

    for filename in ("主图/主图视频/a.mp4", "包装标签图/b.jpg", "商品资质/检测报告/c.png"):
        target = tmp_path / filename
        target.parent.mkdir(parents=True)
        target.write_bytes(b"test")
    controls = _web_controls({"商品状态":"暂时下架","重量":"1.25kg"}, tmp_path, {},
                             {"items":[{"id":"fix_duration","label":"寄修时长"}]},
                             {"fix_duration":{"selected":True,"option_id":"7"}})
    page.set_content("""
      <div attr-field-id="商品状态"><label><input type=radio>暂时下架</label></div>
      <div attr-field-id="重量"><input type=number step=any><select><option>g</option><option>kg</option></select></div>
      <div attr-field-id="区域库存"><input type=checkbox checked></div>
      <div attr-field-id="寄修时长"><select><option value="1">一天</option><option value="7">一周</option></select></div>
    """+"".join(f"""<div attr-field-id="{name}">{name}<input hidden type=file
        onchange="this.insertAdjacentHTML('afterend','<span class=ecom-g-upload-list-item-done>完成</span>')"></div>"""
        for name in ("主图视频","包装标签图","检测报告")))
    form = dict(controls=controls, switches={"区域库存":False})
    assert set(controls["media"])=={"主图视频","包装标签图","检测报告"}
    for name,paths in controls["media"].items():
        web._extra_media(page,name,paths)
    web._fill_controls(page,form)
    web._validate_form(page,form)
    page.locator("select").last.select_option("1")
    page.locator(".ecom-g-upload-list-item-done").first.evaluate("e=>e.remove()")
    controls["services"][0]["locked"]=True
    with pytest.raises(ValueError,match="售后"):
        web._fill_controls(page,form)
    with pytest.raises(ValueError,match="寄修时长"):
        web._validate_form(page,form)
    assert "主图视频" in form["audit"]["问题"]


def test_web_size_and_units(page):
    """尺码列与输入字典顺序相反，计量框两个模块的单位也不同。"""
    page.set_content("""
      <div attr-field-id="尺码表"><table><thead><tr><th>尺码</th><th>体重</th><th>身高</th></tr></thead>
      <tbody><tr><td>S</td><td><input></td><td><input></td></tr></tbody></table></div>
      <div class="forCreate"><span class="ecom-g-sp-input"><input></span>
      <div><span class="ecom-g-sp-input"><input></span><select><option>个</option><option>片</option></select></div>
      <div><span class="ecom-g-sp-input"><input></span><select><option>盒</option><option>包</option></select></div></div>""")
    form = dict(size_required=True, size_data={"size_table":{"config_table":[
        {"size":"S","spec_map":{"身高":"80","体重":"12"}}]}})
    web._size_chart(page, form, True)
    web._validate_form(page, form)
    assert page.locator("td input").first.input_value()=="12"
    page.locator("td input").first.fill("80")
    with pytest.raises(ValueError,match="尺码表"):
        web._validate_form(page,form)
    web._measure_fields(page,page.locator(".forCreate"),[dict(value="湿巾"),dict(value="10",unit_name="片"),dict(value="2",unit_name="包")])
    assert page.locator("option:checked").all_text_contents()==["片","包"]


def test_web_spec_shared_image(tmp_path):
    from applications.doudian_publish.src.policies import _spec_binding_error, _web_picture_rows

    folder = tmp_path/"图片"
    folder.mkdir()
    (folder/"白色.jpg").write_bytes(b"image")
    product = {"folders":{"spec":"图片"},"规格模板_list":{
        size: {"规格参数1-选择":"白色","规格参数2-选择":size} for size in ("S","M")}}
    assert _spec_binding_error(product,tmp_path)
    assert not _spec_binding_error(product,tmp_path,browser=True)
    rows, first = _web_picture_rows(product,tmp_path)
    assert list(first.values())==["白色","白色"]
    assert rows[0]["_spec_path"]==rows[1]["_spec_path"]


def test_web_freight_name_only(page):
    """店内同名模板需要编号才能选定，选中后变更编号也不能通过。"""
    page.set_content("""<div attr-field-id="运费模板"><select>
        <option value="10">其他</option><option value="11">哇爱_运费模版</option>
        </select></div>""")
    form = {"freight":"哇爱_运费模版","freight_id":""}
    web._fill_freight(page,form)
    assert form["freight_id"]=="11"
    web._validate_form(page,form)
    page.locator("select").evaluate("e=>e.add(new Option('哇爱_运费模版','12'))")
    page.locator("select").select_option("12")
    with pytest.raises(ValueError,match="编号"):
        web._validate_form(page,form)
    form["freight_id"]=""
    with pytest.raises(ValueError,match="唯一"):
        web._fill_freight(page,form)


@pytest.mark.parametrize("child_class",["rightItem","groupItem"])
def test_web_hierarchical_spec_and_barcode(page,child_class):
    """从上层中国码选下层鞋码，条码前导零必须保留。"""
    page.set_content("""
    <div attr-field-id="商品规格"><span>鞋码</span><div class="forCreate"><input></div></div>
    <div class="leftItem" onclick="child.hidden=false">中国码</div>
    <div class="rightItem" id="child" hidden onclick="document.querySelector('table').hidden=false">36-37</div>
    <table hidden><tr class="ecom-g-table-row row-vertical-top">
    <td class="attr-column-field_spec_0"><span>36-37</span></td>
    <td class="attr-column-field_price"><input></td><td class="attr-column-field_stock_info"><input></td>
    <td class="attr-column-field_code"><input></td><td class="attr-column-field_barcode"><input></td>
    </tr></table>""")
    page.locator("#child").evaluate("(node,cls)=>node.className=cls",child_class)
    form = dict(groups=[dict(name="鞋码",spec_values=[dict(name="36-37",type_name="中国码")])],
                skus=[dict(name="36-37",price=12,stock=5,code="001",barcode="00012")])
    web._fill_skus(page,form)
    web._validate_form(page,form)
    page.locator(".attr-column-field_barcode input").fill("12")
    with pytest.raises(ValueError,match="条码"):
        web._validate_form(page,form)


def test_web_missing_media_stops_before_reserve(page,tmp_path):
    page.set_content('<div attr-field-id="主图"><ul><img src="data:," width="20" height="20"></ul></div>')
    form = dict(audit={},media_counts={"主图":2},reserve=lambda:pytest.fail("不应占位"))
    receipt = tmp_path/"receipt"
    with pytest.raises(ValueError,match="图片数量"):
        web._submit_page(page,"测试店铺",receipt,form)
    assert not receipt.exists()


def test_web_roles_and_virtual_matrix(page, monkeypatch):
    """虚拟表按组合回读，无原生输入的复选框按 ARIA 状态切换。"""
    page.set_content("""
      <div attr-field-id="适用场景">
        <button role=checkbox aria-checked=true onclick="this.setAttribute('aria-checked','false')">室内</button>
        <button role=checkbox aria-checked=false onclick="this.setAttribute('aria-checked','true')">室外</button>
      </div>
      <div class="ecom-g-table-tbody-virtual-holder" style="height:80px;overflow:auto">
        <table>"""+"".join(f"""
        <tr class="ecom-g-table-row row-vertical-top" data-row-key="{n}">
          <td class="attr-column-field_spec_0">白</td><td class="attr-column-field_spec_1">{n}</td>
          <td class="attr-column-field_price"><input></td>
          <td class="attr-column-field_stock_info"><input></td><td class="attr-column-field_code"><input></td>
        </tr>""" for n in range(4))+"</table></div>")
    monkeypatch.setattr(web,"_sales_group",lambda *a:None)
    form = {"properties":{"适用场景":["室外"]},
            "groups":[{"name":"颜色","spec_values":[{"name":"白"}]},
                      {"name":"尺码","spec_values":[{"name":str(n)} for n in range(4)]}],
            "skus":[dict(name=f"白-{n}",axes=["白",str(n)],price=n+1,stock=8,code=f"0{n}") for n in reversed(range(4))]}
    web._field(page,"适用场景",["室外"])
    web._fill_skus(page,form)
    web._validate_form(page,form)
    assert form["audit"]["已读取SKU行数"]==4
    page.locator(".attr-column-field_spec_1").last.evaluate("e=>e.textContent='0'")
    with pytest.raises(ValueError,match="销售规格"):
        web._validate_form(page,form)


def test_web_date_range_order(page):
    page.set_content('<div attr-field-id="有效期"><input type=date><input type=date></div>')
    dates = ["2026-01-01","2026-12-31"]
    form = {"properties":{"有效期":dates}}
    web._field(page,"有效期",dates)
    web._validate_form(page,form)
    web._field(page,"有效期",dates[::-1])
    with pytest.raises(ValueError,match="有效期"):
        web._validate_form(page,form)


def test_web_schema_options(page, tmp_path):
    """只按最终表单解析默认编号，锁定项不可点击，未展示的可选组件不强制添加。"""
    from applications.doudian_publish.src.pipeline import _web_controls

    schema = {"start_sale_type":{"label":"商品状态","options":[{"value":"0","label":"暂时下架"}]},
              "pickup_method":{"label":"配送方式","disabled":True,"options":[{"value":0,"label":"快递"}]},
              "interest_free_open":{"label":"分期免息"}}
    model = {key:{"value":False if key=="interest_free_open" else "0"} for key in schema}
    form = {"controls":_web_controls({},tmp_path,{}, {},{},schema=schema,model=model)}
    page.set_content("""
        <div attr-field-id="商品状态"><label><input type=radio>暂时下架</label></div>
        <div attr-field-id="配送方式"><label><input type=radio checked disabled>快递</label></div>
        <div attr-field-id="分期免息"><input type=checkbox checked></div>""")
    web._fill_controls(page, form)
    web._validate_form(page, form)
    assert {"商品状态","配送方式","分期免息"}<=set(form["audit"]["已核对"])


def test_aurora_from_empty_and_recheck(page):
    """还原影刀流程 48，由弹层生成嵌套行，不能只测试已填好成分的页面。"""
    page.set_content("""
      <div attr-field-id="面料材质"><div class="aurora-select" onclick="panel.hidden=false">选择面料</div>
      <div id="selected"></div></div>
      <div id="panel" hidden><input class="aurora-input" placeholder="搜索材质" oninput="opt.textContent=this.value">
      <span class="aurora-dorami-composition-select-option-label" id="opt"
      onclick="selected.insertAdjacentHTML('beforeend','<div class=aurora-dorami-composition-select-selected-row><span>'+this.innerText+'</span><div><input type=number>%</div></div>')"></span></div>""")
    data = {"锦纶":"20","粘胶纤维":"50","氨纶":"30"}
    web._fill_composition(page,"面料材质",data)
    form = {"composition":{"面料材质":data}}
    web._validate_form(page,form)
    page.locator("#selected input").first.fill("30")
    with pytest.raises(ValueError,match="成分"):
        web._validate_form(page,form)


def test_web_missing_controls_and_pictures(page):
    page.set_content("""
      <div attr-field-id="产品名称"><input type=search value="披肩"></div>
      <table><tr class="ecom-g-table-row row-vertical-top">
      <td class="attr-column-field_spec_0">白色</td>
      <td class="attr-column-field_price"><input value="20"></td>
      <td class="attr-column-field_stock_info"><input value="5"></td>
      <td class="attr-column-field_code"><input value="01"></td>
      <td class="specPic"><img src="data:," width="20" height="20"></td>
      </tr></table>""")
    sku = dict(name="白色",price=20,stock=5,code="01",_spec_path="本地图",_picture_token="data:,")
    web._validate_form(page,dict(skus=[sku]))
    page.locator("img").evaluate("e=>e.remove()")
    form = dict(skus=[sku],properties={"产品名称":["披肩"]},switches={"联盟推广计划":False})
    with pytest.raises(ValueError):
        web._validate_form(page,form)
    assert set(form["audit"]["问题"])=={"产品名称","联盟推广计划","规格图"}


def test_web_certificate_defaults_and_nested_fields(page,tmp_path):
    from applications.doudian_publish.src.pipeline import _web_controls, _publish_after_sale

    sale = _publish_after_sale({})
    controls = _web_controls({"上架属性":{"重量":"1kg","商品状态":"暂时下架"},
        "商品资质":{"检测报告":{"证书编号":"A01","有效期":["2026-01-01","2027-01-01"]}}},
        tmp_path, {}, {}, sale)
    assert controls["weight"]=="1" and controls["fields"]["商品状态"]==["暂时下架"]
    assert len(controls["services"])==2 and all(x["locked"] for x in controls["services"])
    page.set_content("""
      <div attr-field-id="商品状态"><label><input type=radio>暂时下架</label></div>
      <div attr-field-id="重量"><input><span>kg</span></div>
      <div attr-field-id="检测报告"><label>证书编号<input></label>
        <div attr-field-id="有效期"><input type=date><input type=date></div></div>
      <div attr-field-id="quality_problem_return"><input type=checkbox checked disabled></div>
      <div attr-field-id="supply_day_return_selector"><select disabled><option value="7-1">七天</option></select></div>""")
    form = dict(controls=controls)
    web._fill_controls(page,form)
    web._validate_form(page,form)
    page.locator("input[type=date]").last.fill("2027-02-01")
    page.locator("select").evaluate("e=>e.remove()")
    with pytest.raises(ValueError):
        web._validate_form(page,form)
    assert {"检测报告","七天无理由退货"}<=set(form["audit"]["问题"])


def test_size_chart_create_and_recheck(page):
    page.set_content("""
      <div attr-field-id="尺码表"><table><thead><tr><th>尺码</th><th>身高</th></tr></thead><tbody id="sizes"></tbody></table>
      <button onclick="sizes.insertAdjacentHTML('beforeend','<tr><td><input></td><td><input></td></tr>')">添加行</button></div>""")
    form = dict(size_required=True,size_data={"config":{"S":{"身高":"80"},"M":{"身高":"90"}}})
    web._size_chart(page,form,True)
    web._validate_form(page,form)
    assert page.locator("tbody input").last.input_value()=="90"


def test_web_sparse_merged_rows(page,monkeypatch):
    """网页普通表的第一列跨行，平台补出的交叉组合必须可明确停用。"""
    page.set_content("<table>"+"".join(f"""
      <tr class="ecom-g-table-row row-vertical-top">
      {('<td rowspan="2" class="attr-column-field_spec_0">'+color+'</td>') if size=='S' else ''}
      <td class="attr-column-field_spec_1">{size}</td>
      <td class="attr-column-field_status"><input type=checkbox checked></td>
      <td class="attr-column-field_price"><input></td><td class="attr-column-field_stock_info"><input></td>
      <td class="attr-column-field_code"><input></td></tr>""" for color in ("红","白") for size in ("S","M"))+"</table>")
    monkeypatch.setattr(web,"_sales_group",lambda *args:None)
    form = dict(groups=[dict(name=k,spec_values=[dict(name=v) for v in vs]) for k,vs in
                        [("颜色",["红","白"]),("尺码",["S","M"])]],
                skus=[dict(axes=[c,z],name=c+z,price=10,stock=1,code=c+z) for c,z in [("红","S"),("白","M")]])
    web._fill_skus(page,form)
    web._validate_form(page,form)
    assert page.locator("input:checked").count()==2
    page.locator("input[type=checkbox]").nth(1).check()
    with pytest.raises(ValueError,match="销售规格"):
        web._validate_form(page,form)


def test_web_tree_and_generic_create(page):
    page.set_content("""
      <div attr-field-id="鞋面材质"><div class="ecom-g-select-selector" onclick="tree.hidden=false">选</div><span id="chosen"></span></div>
      <div class="multiSelectDropdown" hidden id="tree"><div class="select-tree-treenode" onclick="chosen.textContent=this.innerText;tree.hidden=true">网布</div></div>
      <div attr-field-id="系列"><div class="ecom-g-select-selector" onclick="menu.hidden=false">选择</div><span id="series"></span></div>
      <div class="ecom-g-select-dropdown" hidden id="menu"><span class="newSKU" onclick="editor.hidden=false">+新建</span>
      <div class="inputItem" id="editor" hidden><input><img alt="确认" width="20" height="20"
       onclick="series.textContent=editor.querySelector('input').value;menu.hidden=true"></div></div>""")
    web._field(page,"鞋面材质",["网布"])
    web._field(page,"系列",["经典"])
    assert page.locator("#series").inner_text()=="经典"


def test_delivery_scope_and_scheduling(page):
    page.set_content("""
      <label><input type=radio>48小时内发货</label>
      <div attr-field-id="发货模式"><label><input type=radio name=mode>现货</label><label><input type=radio name=mode>预售</label></div>
      <div attr-field-id="现货发货时间"><label><input type=radio>48小时内发货</label></div>
      <div attr-field-id="订单库存计数"><label><input type=radio>付款减库存</label></div>
      <div attr-field-id="预售发货时间"><input type=date></div>
      <div attr-field-id="定时上架时间"><input type=datetime-local></div>""")
    form = dict(days="2",reduce_type="2")
    web._delivery_choices(page, form)
    web._validate_form(page, form)
    assert not page.locator("input").first.is_checked()
    form["controls"] = dict(delivery_mode="预售",fields={"预售发货时间":["2027-02-01"],"定时上架时间":["2027-01-01 09:00"]})
    web._delivery_choices(page,form)
    web._fill_controls(page,form)
    web._validate_form(page,form)
    assert form["flags"]==["预售","付款减库存"]


def test_web_prefill_sort_and_remove(page):
    page.set_content('<div attr-field-id="商品规格">'+"".join(f"""
      <div class="group"><div class="skuNameBox"><span class="specName">{title}</span></div>
      <div class="specOperations">
      <button onclick="let g=this.closest('.group');g.previousElementSibling.before(g)">上移</button>
      <button onclick="this.closest('.group').remove()">删除</button></div></div>"""
      for title in ("版本","尺码","颜色"))+"</div>")
    web._prepare_groups(page,[dict(name=k,spec_values=[]) for k in ("颜色","尺码")])
    assert page.locator(".specName").all_text_contents()==["颜色","尺码"]


def test_web_manual_product_panel(page):
    page.set_content("""
      <div class="itemSelected">家居 > 收纳</div>
      <div attr-field-id="category_properties">
        <button onclick="panel.hidden=false">手动选择</button>
        <div hidden id="panel"><div attr-field-id="品牌">品牌<span>测试</span></div>
        <div attr-field-id="产品名称">产品名称<input></div></div></div>""")
    web._confirm_web_category(page,dict(category=dict(first_cname="家居",second_cname="收纳"),
        properties={"品牌":["测试"],"产品名称":["整理袋"]}))
    assert page.locator("input").input_value()=="整理袋"


def test_web_measure_rule_and_group_item(page):
    page.set_content("""
      <div attr-field-id="商品规格">
      <div><span>选择规则</span><div class="ecom-g-select-selector" id="rule" onclick="menu.hidden=false">请选择</div></div>
      <span>套餐</span><div class="forCreate"><span class="ecom-g-input-group">
      <span class="ecom-g-sp-input"><input onkeydown="if(event.key==='Enter')document.querySelector('table').hidden=false"></span></span></div></div>
      <div class="ecom-g-select-dropdown" hidden id="menu"><div onclick="rule.textContent='单品';menu.hidden=true">单品</div></div>
      <table hidden><tr class="ecom-g-table-row row-vertical-top"><td class="attr-column-field_spec_0">组合</td>
      <td class="attr-column-field_price"><input></td><td class="attr-column-field_stock_info"><input></td>
      <td class="attr-column-field_code"><input></td></tr></table>""")
    form = dict(new_editor=True,groups=[dict(name="套餐",spec_values=[dict(name="组合",measure_info={"values":[dict(value="组合")]})])],
                skus=[dict(name="组合",price=2,stock=1,code="A")])
    web._fill_skus(page,form)
    assert page.locator("#rule").inner_text()=="单品"
    web._validate_form(page,form)


def test_web_size_image_result(page,tmp_path):
    path=tmp_path/"size.jpg"
    path.write_bytes(b"test")
    page.set_content("""
      <div attr-field-id="尺码表"><label class="uploadButton">图析<input type=file hidden onchange="chart.hidden=false"></label>
      <table id="chart" hidden><thead><tr><th>尺码</th><th>身高</th></tr></thead>
      <tbody><tr><td>S</td><td>80</td></tr></tbody></table></div>""")
    form=dict(size_required=True,size_path=str(path),groups=[dict(name="尺码",spec_values=[dict(name="S")])])
    web._size_chart(page,form,True)
    web._validate_form(page,form)
    page.locator("td").last.evaluate("e=>e.textContent='90'")
    with pytest.raises(ValueError,match="尺码表"):
        web._validate_form(page,form)


def test_web_picture_modal_and_preview_binding(page,tmp_path,monkeypatch):
    """真实文件选择器只在模拟页更新预览，替换另一张图后必须拦截。"""
    path=tmp_path/"白.png"
    path.write_bytes(b"image")
    page.set_content("""
      <div class="specPic"><button role="switch" aria-checked="false"
       onclick="modal.hidden=false">添加规格图</button></div>
      <div id="modal" role="dialog" hidden>开启规格图
        <button onclick="modal.hidden=true;area.hidden=false">开启</button></div>
      <table><tr class="ecom-g-table-row row-vertical-top">
      <td class="attr-column-field_spec_0">白</td>
      <td class="specPic" hidden id="area"><label>上传<input type=file hidden
        onchange="pic.src='data:,image'"></label><img width="20" height="20" id="pic"></td>
      <td class="attr-column-field_price"><input></td><td class="attr-column-field_stock_info"><input></td>
      <td class="attr-column-field_code"><input></td></tr></table>""")
    monkeypatch.setattr(web,"_sales_group",lambda *args:None)
    form=dict(groups=[dict(name="颜色",spec_values=[dict(name="白")])],
              skus=[dict(name="白",price=10,stock=2,code="001",_spec_path=str(path))])
    web._fill_skus(page,form)
    web._validate_form(page,form)
    page.locator("#pic").evaluate("e=>e.src='data:,other'")
    with pytest.raises(ValueError,match="规格图"):
        web._validate_form(page,form)


def test_first_detail_inherited_once(page,tmp_path):
    page.set_content("""
        <div attr-field-id="商品详情"><ul id="previews"><img src="data:,first" width=20 height=20></ul>
        <button onclick="file.click()">上传图片</button>
        <input id="file" type=file hidden onchange="previews.insertAdjacentHTML('beforeend','<img width=20 height=20 src=data:,next>')">
        </div>""")
    second=tmp_path/"second.png"
    second.write_bytes(b"image")
    web._upload_new_details(page,["首图不重复上传",second],web._first_detail(page))
    assert page.locator("img").count()==2


def test_web_icon_label_upload(page,tmp_path):
    source=tmp_path/"label.jpg"
    source.write_bytes(b"image")
    page.set_content("""
      <div attr-field-id="包装标签图"><ul><label onclick="file.click()"><span>＋</span></label></ul></div>
      <input type=file hidden id="file" onchange="document.querySelector('ul').insertAdjacentHTML('beforeend','<img width=20 height=20 src=data:,label>')">""")
    web._extra_media(page,"包装标签图",[str(source)])
    web._validate_form(page,dict(controls={"media":{"包装标签图":[str(source)]}}))


def test_virtual_sparse_combinations(page):
    """虚拟表格先扫完整组，再按行键返回多出的两行停用，回读需覆盖所有视口。"""
    page.set_content('<div class="ecom-g-table-tbody-virtual-holder" style="height:85px;overflow:auto"><table>'+"".join(f"""
        <tr class="ecom-g-table-row row-vertical-top" data-row-key="{color}-{size}" style="height:50px">
          <td class="attr-column-field_spec_0">{color}</td><td class="attr-column-field_spec_1">{size}</td>
          <td class="attr-column-field_status"><input type=checkbox checked></td>
          <td class="attr-column-field_price"><input value="12"></td><td class="attr-column-field_stock_info"><input value="1"></td>
          <td class="attr-column-field_code"><input value="{color}{size}"></td></tr>""" for color in ("红","白") for size in ("S","M"))+"</table></div>")
    form = dict(groups=[],skus=[dict(axes=[c,z],name=c+z,price=12,stock=1,code=c+z) for c,z in [("红","S"),("白","M")]])
    positions = web._virtual_sku_positions(page,page.locator(".ecom-g-table-tbody-virtual-holder"),page.locator("tr"),form)
    assert set(positions)=={("红","S"),("白","M")}
    assert form["excluded_combos"]=={("白","S"),("红","M")}
    web._validate_form(page,form)
