-- 对齐 kwaixiaodian.collect.video._fields 的输出。只登记缺失版本，重复部署保留原定义。
INSERT INTO collect_schemas(platform,data_type,schema_version,description,schema_json)
SELECT 'kwaixiaodian','video',1,'快手小店每日合作视频商品指标','{
  "type":"object",
  "required":["视频ID","商品ID","达人ID","视频标题","达人昵称","发布日期","采集日期","成交金额","成交订单数","退款金额","商品链接","视频链接"],
  "properties":{
    "视频ID":{"type":"string","description":"快手视频编号"},
    "商品ID":{"type":"string","description":"视频关联商品编号"},
    "达人ID":{"type":"string","description":"推广达人编号"},
    "视频标题":{"type":"string","description":"视频文案，缺失时为空字符串"},
    "达人昵称":{"type":"string","description":"达人展示名称，缺失时为空字符串"},
    "发布日期":{"type":"integer","description":"视频发布时刻，毫秒时间戳"},
    "采集日期":{"type":"integer","description":"报表业务日北京时间零点，毫秒时间戳"},
    "成交金额":{"type":["number","string","null"],"description":"平台返回的当日成交金额原值"},
    "成交订单数":{"type":["number","string","null"],"description":"平台返回的当日成交订单数量原值"},
    "退款金额":{"type":["number","string","null"],"description":"平台返回的当日退款金额原值"},
    "商品链接":{"type":"string","description":"商品地址，缺失时为空字符串"},
    "视频链接":{"type":"string","description":"生意通合作视频详情地址"}
  }
}'
WHERE NOT EXISTS (SELECT 1 FROM collect_schemas WHERE platform='kwaixiaodian' AND data_type='video' AND schema_version=1);
