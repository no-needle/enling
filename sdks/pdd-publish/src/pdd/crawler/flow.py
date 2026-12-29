from PIL import Image, ImageDraw, ImageFont
W,H=1800,1100
img=Image.new('RGB',(W,H),'white'); d=ImageDraw.Draw(img)
try:
 font=ImageFont.truetype('msyh.ttc',28); small=ImageFont.truetype('msyh.ttc',22); title=ImageFont.truetype('msyh.ttc',40)
except:
 font=small=title=ImageFont.load_default()
def box(x,y,w,h,text,fill='#EAF2FF',outline='#3767B1'):
 d.rounded_rectangle((x,y,x+w,y+h),radius=14,fill=fill,outline=outline,width=3)
 yy=y+12
 for line in text.split('\n'):
  d.text((x+14,yy),line,font=small,fill='#17202A'); yy+=30
def arrow(x1,y1,x2,y2):
 d.line((x1,y1,x2,y2),fill='#4B5563',width=4)
 d.polygon([(x2,y2),(x2-14,y2-8),(x2-14,y2+8)],fill='#4B5563')
d.text((420,25),'拼多多营销利润数据采集应用流程',font=title,fill='#163A63')
box(60,110,260,90,'CLI任务入口\napplications/pdd_crawler/main.py'); box(390,110,260,90,'读取JSON任务\n解析shop/date/scopes'); box(720,110,260,90,'dry-run?\n校验后直接返回'); box(1050,110,300,90,'初始化PddClient\n与浏览器会话'); box(1420,110,300,90,'CDP获取anti-content\n动态字体与Cookie')
for a,b in [((320,155),(390,155)),((650,155),(720,155)),((980,155),(1050,155)),((1350,155),(1420,155))]: arrow(*a,*b)
box(80,300,480,110,'StableCostCollector\n推广列表 scenesMode=1\n标准化商品推广行',fill='#F0F7E8',outline='#5B8C3A'); box(660,300,480,110,'WholeShopCollector\nscenesMode=3 + 计划信息\nqueryRangeReport汇总',fill='#FFF4DE',outline='#B7791F'); box(1240,300,480,110,'ProductCollector\n商品效果分页\n逐页字体解码与校验',fill='#F7EAFE',outline='#805AD5')
arrow(1570,200,320,300); arrow(1570,200,900,300); arrow(1570,200,1480,300)
box(520,500,760,100,'ProfitRecord\n字段标准化、日期/金额/比例校验、重复业务键检测',fill='#E6FFFA',outline='#2C7A7B')
arrow(320,410,700,500); arrow(900,410,900,500); arrow(1480,410,1100,500)
box(520,680,760,100,'按 data_type 分组 → CollectionStore.save_snapshot\n写入 collect_batches / collect_parts / 明细',fill='#EAF2FF',outline='#3767B1'); arrow(900,600,900,680)
box(520,850,760,100,'统一 MySQL 采集库\n返回 batch_id、count、records',fill='#E8F5E9',outline='#388E3C'); arrow(900,780,900,850)
d.text((470,1010),'浏览器负责登录态与反爬参数；HTTP负责采集；动态字体解码后统一入库',font=font,fill='#374151')
img.save('pdd_profit_collection_flow.png')
