"""动态字体解码使用的 0-9 参考模板（静态内嵌数据）。

为什么不读取本机字体文件：生产 Windows/Linux 安装的 Arial 版本可能不同，
所以把一次性生成的参考字形压缩并内嵌到这里；运行时只与固定模板比对。
生成方法：用 Arial 160px 逐个渲染 0-9，按黑底白字裁剪、缩放到 32x40、
居中、0.7 高斯模糊并归一化，保存为 uint8 数组，再 zlib + base85 编码。
本文件只存模板，不存任何 Cookie、字体响应或业务数据。
"""

# base64：把嵌入的 ASCII 文本还原为压缩字节。
import base64
# zlib：解开生成时对模板数组做的无损压缩。
import zlib

# numpy：把解压后的字节恢复为 uint8 矩阵供匹配计算。
import numpy as np

# 固定 10 个数字的 uint8 参考模板，形状为 (10, 1280)，每行像素范围 0-255。
_TEMPLATE_RAW_B85 = (
    "c-rlHXLu9Wwzj8eBw6kSTxDDC-Spl91d;;|At8lw2yiF~Cn1y&LP>IHri7eOOdt?qLJPh3fB{q7XmRho%a&x7X_EY{kz6EM%J<_w"
    "&;50G{@^Ulp1o(U^1kodc6MC@K{1R61H(|nuGc^?QC~@9Y<zrdM3AQlv-}0mF>w6y1J@pBW~5!&|HZff2cDUk?=vy!L1}Zl21a{x"
    "$-T|vz4@kQ$>LkpDoUejZElupC|X%{W1*zy2mGKfv*a|bD0y%!dH<=Wl}d(|XM7RZ^#iQ${B$KtH(XyfGCW8UIdT2N7KT+mo#Tla"
    "%&2JWRhgD)I5yc=NWlIa0^U2{%xK##j1U=ifd_7`WVDJKliYZQzY(I()SK-(x@?0O=l&MG@j$I-ia+=1-V)FEvm!>Pyfez4o8D_>"
    "IipqH7%b@dCV~N%6k4YA3r`eQ7oO6}GWFX7@SgqR{u^r;w)IFDtWYrO5vgZN=DA@#cFbjV5u+#5Mhol^=b8Deo_;>j9__KC!Z$K$"
    "JzFr#1%cOBu{zbA1l;s{<MFptI=1R7FBB7RZ(v#ZnJ{yE*l9V-HtY~%nB-s!%SsPP%npnvIV@$_mV*)u3pv)NWtw&en%jf+HZyG7"
    "u@DRkJ0pjW`-9kQeqO+j4UAU)M;L~MpX2O1%<Z`N2hM&b9PH;g`*xf5|KI$uKGxRyeuwo*4#56eezCT{=AU7I{z>%=D?4fB`!MxM"
    "ei+(!Irn{U###Hm%lo2;^M`qGKAGc$=I4_I=acu5Gh!zg`4G;xXqL0t`Oe|a_u)tZ{5$Lj_(#q6erEo$xfc8*B^;hX`>p{0Qe5mW"
    "=&=h1UTN1d<tx0<F8`zpmzemc-_l}6uTC8&GE5efRL%MK6i=edzY}l4<CPnYE{QsfzXh9ZKKE{bh>L%R!1pgUvs&4eF(TuZaPP(0"
    "N-fipx^{e|1mbJmLn%0X`n<kfJK~3|&Q{P&d&QHJ$;l^;@tOH$P)`60!v1}?Rz;B-S#z@t;#*aHYq7*M0SJ62?|9giA6m*DBu(_;"
    "TjUqX1jsLGnOTpo9b7&k$dPB6pKxP-N{Ee=^cCUOGT7hdH_L3tGyK$s85IS__UqR#E|724%J&?*=kfCw*^iO}de49oPGPgo)sPHB"
    "wHyz#w4?C(-~1t~jp^v<(8*6(*m0gy(1h<(Yc<-AUUmd01breBw>_v-G5QV*JA(5B?m@$r{FYs(rnN?MmmR@zp2$-&WbTi5i=`y3"
    "V;P;P9TmEZqsD)__ijOhie|NNw6%?liQT^cCrM{AN}IsQGPJTj=lrIWrk?d-0oz~J%1N4GAc5EC-`ep}|G0J4Y>z$kXbVNtv`Sj}"
    ">e9AZg92UbeITRt*h7AAQZ!fPrT)4qF<$J-CotU0%pSNa?dHKXGlqnEITAdsE@5VN#Bu1jgb;6M0fBc0sJYz^vlkHrZc@-J>~^Sy"
    "yI9&S$N$;?&;CENFE7_HjP?A$**)gm$a(?8dVYZ{(I+~gUq9RV$qvPNJS+JP@*{3DK_ZyFhd4YsJ|R9fGT7Uhhg#ylpfQX8d*<G="
    "tc=IkkF1*><w2PI0uhL(?6_atAXlq38d52(dU14qv}1R{Lxj<*AJ(d9ifV6dkt#G4MM+=peZ#%$2g2BGIVze_*1WuS^w5#>&&uUA"
    "Lsp-D+tv6ABKX^UwU%y5{eEhEs3atM+?N+CHCnpi<OqAi_j3C%1IkzZiFbk=34%xP?7c_sDxq{#*_J@=0}$cAK)I7&n&?g#_l@8V"
    "1NPOkdR5w+P(TsUo9P-IQ@GHpr{ti{Z>6dAY~^Zi)DHDrTBM;BHwK!1Ya;wmGoX$G!H{2k*T1T3s@P`+KydNqI>0Zdp}-@~lfT(@"
    "@Rv{em;wwuV0%NS-41j136Mzom=!!C>O`9nzi=CbQ^U>919eHvBK2(fN-xx^0|;XFHn4j2qlqG`W<vb$9C*BXdyv%vNchZp*sj+q"
    "ZjN`bX6F0Ny4$AJDYF-OS$P~0Nd9$S28im_*CAHC6SI$6`K+DQsb8;+5cW3noCj_F3l6hAdv$~m={>j4lq02Z^ey+7g!VRLqKGB8"
    "8z?PVedc{XelIi6eOS^f1;eWH_l)u2^`1Lm#>sMxmTG&pCe8uxJ$KZ~v=*4V>cVV^px4~E^N=06Dwb8{{xq%+(R*7S6OWXUT3Y&e"
    "WlZn6!94YB9k=dt9|Z_{pD5=3kBg0rR#Tijt`p*!uiSCWsYXDX1=|KV5g2MV49*a}y9&T+)sMqG97N_rz?Hu~i~b@zbn1*%@4hw3"
    "d`uYVz+usIG5`$P)}q`T^YK^4!C(w^pI<;3vK`A<3|e+Q3dj7m*JzA?S`JEfjkABBYRGoI$MYx265Ng-5NphKy+?d7=Rz3I<}jnN"
    "o$wISpEY=h3f#qEF_8XZ!u(wMmWO}~eFx9mdFFn4R{H%@Tjvb$5}2JL;W=#0)dEO=8u(9Mmv?^oAP*BSApB>ZD`|)Hr)X(vk!wgw"
    "R&;u%Kha}e^stp;$=Vkef7yNDOnQ}?rlgM+`SH4r|APlW<`mi65@RKSlBhSodjh#Zo;t(LxJu!GQ!T8n{lS7TN5X*bB{Of!b!_vo"
    "1Vap<o}U$vIx=U8xYM-|zTdxcX}u<At{b-rEFz_mBpVOM^n{}@{<I9((ar#F1^oWUaw=-F=6m$)7!Tap2<+>47|*c0Q6GJ|X??s&"
    "z!|a|EBhlHH-?T&Uq4@alaJ1iJSqiF_j54Oc`!I`0_YLKV|oUur;C?);k_U}ls19)n<u!0er1F`Y6;Bk9X-T@mR@O~>Gq5Tmgxy`"
    "?msT^U)!!0%4w=Gb!iaaG6M`ck(pOo-%e|(@}o1vmQjv5CB9Swe_?dG_O!1@`dCIP?*7l0jSclpa)ADAd1sf#Ia+{wxAzY0|6xb+"
    "*^DYBP0R8QzTsj%1Fui8L@bs>O<JGYNJBO_KH4Jxq8JabJO~_#$LnZ4RrO;y&nmeg+$LOrm?g7kI9q2zc%ONBOb1)HP0TG30p?_}"
    "7eW7PN}X15HiD~9gwVm+-h3~-kV8^duelq;12P&vddmAl9Z_@sy}#LL$NGMLDI@3k?oe}n9trhLt2h^dVLt0hHH`AfWYY;y$B9p&"
    "K-K>s#t^6Xp2I(DwubfaV?-FS1t<pjY9{QD7j>jXtJh@C_3MmU1Q!M`<(_Fg91Sl;Tt7@#>U4^`^TM1A@h|X9SOtJVt4Mv<@OgMa"
    "t6!_MtUP=BJ6wE)4_lB@pwcpm^d+5?ogcaWxg6rN?$zZ(yOU4cFKi(hvf<A~-RMggvgm3V#5b*wHZ`}YNRn*%>(D!X-2sm9y+*IQ"
    "R$zojz<(>Uf14lUV){XN_I`us?l{fCt4CK3uAUm{L0C91CU6yp8Q@uj#LIz)TH~~T1Me)!FOJ$YW6lxr@lo!$EwkG@=Q1*{PIs~X"
    "1H^IE$tF@=yuib{T@d#ZR3oNrp>;c7@^v1R6I*uNYi_zyZ_|!CPrfE&ZQ2osL5J&T3fQ%EJ3nGe38~EgOQof)*?Io|ex+3XwdH6N"
    "W6h4ay`QQe%XdxMXVs24jy~N?HXa)p{ZpegyC8md6)C@)=pg~=tGAsm`6f@Je6hq&7--Fodwr6jB#SqO3y1(Kb^x^3WmMha0V0%V"
    "#SS0lNIjI}NzSO9H9J3YODU<$n9C((D|Vjv^H)ku{x=56r?(w*pYcFJR_}=y+F7%sPGiorP||Z_olvWGVf>ydQjzviCqlNg^Mb$0"
    "Cp9^%BqB(TFa(nSa^H6`lxQ4&f_N;*R5DG6CItKY8Aib11I-Lwu{=iX=L=5Gi?}4$X`9dQ+`MU{VQks`Or_JxuKuuj<NA+1P+oin"
    ")uE?b>S}9@qpm>->W5ZVUt3-HYcK|O4G1F|b@$L1$RDj%s~S&+V!W8!RrN6Hx<-AY%J6(ceQog(&@X*I-;!iHw(rkS>2$K|KW$I?"
    "ZZ-(agqOeAbOa4GtbavpfWNOHNOALFvH#v+Gr+2U{V&>g)~HoB^Mf7Fd&S*M+xZ3Hl3z^1-{dDFAhgJD2=@2r&^|QY2D&sB)VL$h"
    "o?D>P>?g^=cvrbfe5s}_5H2aZ7L9k6+b=4Z4!zb49aFL!F<mYk_)`<xK~<Uo?AI9wL-Edn77gtNZQ0s)%mDg?0S;Z|a9jqZRo@%#"
    "YJu*%1TnXN7BP(UNGKoe%?`Nb`F>kN)75LeZJkKy(N>nt|IpdGT#E1q-&bqNM<axQ&bVO#CQzq$ayhgZDI^@+y?lMV+#pgBQ!uiu"
    "f@bQrL<Yvcy<qjX8&=Mp809VMsgAtB-AxQr@$KAgS6`M^)znlLW&N>wtZz5o#A7eFYqf3ZIdyVQURJ9qN?vwrWvr-kxrSa!2dh*o"
    "8p;au3rcF`G)pP+_l`F12XTe3(*gGK+q*uUk@((%O_z$=87*0vGTO<2pM5q|kPHCwZ$?QxogJOs#REUT*~I9m%H%i${qXxfv$U$@"
    "{ER?*kQogC)pyF7X04vg{kKuSANawNufHB|Lfr_D#QRFUPJYp#DWF0ZPj7ECT1be$sbo9o{CRFj7d}SK3)%Q*l%8$aDYl_t^CF?E"
    "qP4C+8T%*6&A`#GL~;bsaA+2FR{Y-vuwMrc#^BI=d@aI_7X(R2t2iG4_-yni%h!K5yANjm{_}E9AL05hTVGVvl$}j5CFIbONT-bY"
    "1?u&6ImxPDf9Q&tR@ya{(BOFbmIy%{retUU%l#bNL-=u*Nq5?HY{TAAcm@yM-vC%JcbP<J3}}>a9dQ^|uY59%!*_`DyN>|>sWO(u"
    "x^nUm;Sf0Ww<=nz$y;mSH?Y?guK@q4a)17KV3;H%ZpwG5jTEr$opGHEfFHj0xf}p_Q{L_4hf=P+s0R41%-h*t)U_aC=%?2!IDV&U"
    "leV@~(Eq4O{VKMHogjSgvESb)Y%utzM$uSuZ`)hu^nxey8@k{J1HVkYu=~?7z4{*r2K+SKz)!;iJngMf*dBgs1KV{qNN}qF5jqoI"
    "k_c$9#6^dA_X3y*-!=U0RR^x7Wn?|Mm9lnfxGP~UkA!`E;8{hBp}_-Ef5w3iOjQ!xW%%~zO&W?+8XCYPMK+~xi0P(;nCpZTkVMIr"
    "{M#w}_W$vuLdi0!yrgJ;x4?0{mei^Wf15inG)NLPVQs3E(W!G*`Wu~65WTmGV%6De`nmIs4dCgQ+W_(3o8Vx~FN<?Xt>)#IVM1ft"
    "0XRN0Q>~*b)_S9cX6`v?A6INL5uEs8yX#1G!?6esK)B7zqqOqNBOOdy2(Itn$Vj`fGZIb-lOzM)D_`Mbrtf);95Xat!tIbhJXNjL"
    "JRZkAj$npZLlFcM3Izmriipds0<O~<K|uFM;0&3-%fkU09nh69db9WX8U{L*Vm{#>Jaqb}tJi(Ca7zCGr!M&wlk9I{nTi#D9<iV7"
    "zn@c9RZ~^^`bJV>a3^EK!p}l~wPaz!%%eF?N{)Z1HB@`;)2$<2jou%92RfalE7w15Rw?RB@^cEx8q^f6E<c%Q09?G-$CO^%e7mr{"
    "z3lqdd5LdL`*cqloCei+HIdV2dGVPv;BAFQ_H6C&0Cz``lV|ALdkfWCruoz`$d9~!&$(_At9UR!*dEF<BuKt<zfHxIo+{nok9OMi"
    "WX`7n-5CNC^*`7I0ep9i5a!Q-`B~}VSQEJrbA9gx)xng0?uqhZA8Pa+Ovxfo)9=rZIRp8pIXMW!B7w<5fBj7nY7Ro`jrj`;NofP7"
    "`ec}yV2FFKt7den8__uQk3mW$Ge!x_?Q5%ycGP2WF{@{CrkN37+<z<RzlyV<?+V{Y)99IsRc6(d7x6pvr=hD2`f(U1CCg6t6Poeg"
    "C-6|wVh_{~ai5<DYDmG-9>K^?5V{Fo-+pU2$B6|A$6K_z_Pg(S^E)p@2*mR;HF~;iy&q~Q{~tev{3gBj&oCD*JP4=AMGq8Ow)Ol7"
    "qdZImu6O|vCwso@z4+iDN$j*AU$wK0{Nc>b3l?_#&=pTxDTb{7>)PQx2QI#>Ct0fH;liE;34&&yDVBk(-!5%xQ9!#-QGEJie^Uj_"
    "W5~)2d3ACX=YaBtf-7GQ@i0puxWKFb?5!v70s&4vvt#ZcZ$YolDc{x4K!9Vy#jXO>?(YaNVhIQTMjsRe#r3nLFNO;3u)zPOW!umv"
    "pZyZd!y?X0DaPuc6@Ny9{X!d~?KQX-tzLCEiU;xgJipLv6ciTMagr)swJ(V4ZzfKA*KACivFLcSwu7!dJQ@xV6FNGX4QJQjxoIjr"
    "Q~&!I1EaD4eHh^}?MADXZ9X^A)fzfLoyMN#YWv-Hts`_{LUIkQQ)Mso;aMl}>k3I7RkR`0YHtejoSm+Ma(<}4y)}^naTs;JO{Z7f"
    "{fCRyBE}C(0$@Pqe(q~^ZK%hbYyb=OKgSBJ7C^zE(^9QY^<av#)!A|1RV5VM)%hlXXZ=>dxZ8jv<mZP9tqLr7z<&U>QTdDeSX~_A"
    "@Wy?WUfX&+L10~!^WVTdo;TmaDriH5!{FAEw)K>)$33}AAx!aSeXYZIBJ!9NWa1k`t$uh&Ia9JZo$Wtj>yP6;>#JEkl|9wTI=bLR"
    "{{b0Sc07u(aid~#7JS;O)m}EH@AE}Dqo-d^b+9qLBpIBt{YpGxb@d1@;fAXBH73*7zW~*#e3_?>*Sjw$1wl0bJsTVcc3%U#Pai2j"
    "Y~bmin&8gNwHVxnJ@{~=M$>XM)CR@E#YvB{vhHv2<JsV}{J^+`gcv{m-;!RN_gT8&AO3gn&)GX9DlR@gE-KjDsW<#{kDR_f<>uqe"
    "%*Qu>TQ@Dz&8%Fa_MvlreO@Ky<Z+EsTA6)#cBqLsk2(xYdfo!4PYv*|mD5L?vy%pOpEM#Gl3b#J0>s__+xPpuVj0b<OMf2L1-OW?"
    "9i`Brt-JgM-2V#-8~)ja8bIS^KSuI9>FuoNY8_ku>v$jT{vRRm8ha2jl;%}u%YqlYAG&AlHzv4r-v7g$$6l60K|E@d&xt{Qs&q`v"
    "djFpLRX!`ZER#M~Xjt9&myDh*neC4CsA<#k;eX{#H}DJ5gjcMdEuPhL!4GwMI|sb2z$m{9hNi;mtG?<10GQ|eQbtd`oMd1SyifxG"
    "I6K4v>vGnFUs~XT*2Q?jD4)&ARzXW*Yky~gLyv@0?Aih#D7ni!V~HQOF;_)v3X|W7^6S&bCv5W0Ts5O9*%ROCtcZQ=w;AAm4Ozc$"
    "T=vEKLyv1TRLjeqgS!&}Dh!$VYasw|X-#=~O^b%1D$gv6?4~yWD7=R+zawK=lGC?HmQ_AmH`=>96i`v*!jm~IB-|V-D=I1jeoeRK"
    "9iJE8=>dpn@Xpt*v__hHX48^cvp?N*CP%8Fq%XD&G`>ODZy%gKS#jc@@&2B!uAct!vyVbcKvTT8zky$i*A+s`w`|u?4?buMfS~#A"
    "gSHmI2Pph52tI&l!UH9AyM7(q!=Q0dzumQfA0JP3L{RV5m4M%}r<)c#)M;WWRH51}{umYvoeZ|^WHjGAUUxTk;=_mwaF?!Omw95r"
    "y;gyTP-$^IEb=mU`M~miqvvPkOb3%5&%?q_0{(9KCB*!BpEUsB$kbRKCf-pG?eITGn5AWY1b1fvI&2u?IwzNdx?h>z^}yYx11V<8"
    "*8qVb;!jGodR6KNK7!8VgA#6|kAVQ8xbp^gzrk%zCiHSzZ_bNy;~N`<fm2hs0Ll5%fDZ}DTIhc;@|XK&4TAWR#Qx(uuKxrCIL26M"
    "1d;2rq5nZO<=_21dC#Fs&#P6?U(4OmO@M_V3on&HQ;mfCy-iXD$zAaMb47G_20-|IN36M&Ti2%I=!Z()P<V6WM1Ru^0{zwgvo;;O"
    "^*A%@$(>W%=MD9@xL|C6e<9Iv96b&5cNbuYP56h~Aizi$`?cQxB>-M>{5m?!&xNp@02B1>H#_On{byOv?w#5)Goi0}|Ci_5f7!Xb"
    "I+<a6vbvnJUk>y%MZdn&j}^*j!~MvnR!EX<g{S8P33~d!^Y1lLZ~|p%C-?6?dZ$RLA*Ih&g>@b{>N)G790aMFt1HJwN`k_MEIh$="
    "%wDYQ^a#<YORcPqD%ms6$DV`tf<A*c=V>5DXBmJ58t{DuB%`XI1~_)*KT+J~3W{z0V;~n_f)RJXJ!BU~_EcWfVd(ibEmgR*4_tq7"
    "UkLITzzWmCje9LCqgm<kD3FK5+rfV|sl!eE7Zpv&1P99m{f6ULJ-N1fg4ml7HDz#t8Vf(g-T(c`9CG2|oPN}_D*)@X@3M%m$P1jl"
    "b%MJ;_$!E$Er-nF3n2zTP6vJ#g<*c1>p;o6HArCA4teJ_t=DTF#_}M(^5_nx;9sT!77_HH8c^|Rh+jMYz)SEd+4-?fc+X9esSi|K"
    "mnjSEsQ0o0;Ab@lMnQf8+K%CZz7tP0airH^w-fY(rjwSgIyEQ8+u6av**o@=3w0_**Zi=UiD&BoGD}|{UHQS=Z-2Pz_rF>dg?FVo"
    "J^3h>XNdMmDJ7sU)6&Yq+}xrnX?xSt4J%4uSGSD{Gww3@`$yFZn&fU@sZ~umM`tF?FNXU?=fXQh0Q;b~HeP;J0^&e<-h-d##d`QH"
    "E2j<jzq`EO!9V^V3s$XLvvkJrV0VHau)UsPYQOU}N~F+tM|qrj>+S97ECBVEhys0)E&Rk4G2Blggb<KOr}~R<U~+OMsnev5G4NBr"
    "=z*h#nvn_I_nRts{jZ!niTSU)nELe6+a|aYu^)Ctp`{BK8}8Rj_EoFYRU3N}Fd_(EU&?4@mxl-q;qiGfrB&XW?Aqnt!oUR?AV}vd"
    "HM*?*i0d+~w(-c=z5)&&5N@$wJW{Y!)!xqZhI=i2sn#*I=NAtN3knJyIO{-eJ6y&%Zj^rw$@o9HDu!+=x^r~zzLeW}O(d-@OPSDJ"
    "P!Rj*b?HrjYE-RF&8<q3)HG&o8)nkKKm<V_9LT6_RT|sBWsmoM5Nh5~CtSm)u1&f1Br7xR>VXxLLR~CjE~s<fkp2wq-@Xnuu0LCA"
    "|NcKWVXrO"
)

def load_digit_templates() -> np.ndarray:
    """解压并返回参考模板副本；调用方不得修改共享数组。"""

    packed = base64.b85decode(_TEMPLATE_RAW_B85.encode("ascii"))
    raw = zlib.decompress(packed)
    return np.frombuffer(raw, dtype=np.uint8).reshape(10, 40, 32).copy()
