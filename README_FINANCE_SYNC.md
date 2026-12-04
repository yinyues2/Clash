# Finance（交易所、钱包与跨境支付）自动分流集合

只维护一条金融规则，包含用户确认的交易所、Web3 钱包和跨境支付/稳定币卡；不包括中国大陆银行、支付宝、微信支付及其它本地银行。

- Clash/Mihomo (classical YAML): https://raw.githubusercontent.com/yinyues2/Clash/main/Finance_No_Resolve.yaml
- iOS Surge: https://raw.githubusercontent.com/yinyues2/surge/main/Finance.list
- Clash 仓库内同步生成 Surge/Finance.list，Surge 仓库按计划镜像发布到原订阅仓库根目录。
- 每天北京时间 03:00 生成（UTC cron 0 19 * * *），Surge 03:20 镜像；支持 Actions 手动运行。

## 收录范围

不收录已经停运或宣布停止运营的交易所。

收录 Binance、OKX、Bybit、Gate、Bitget、MEXC、HTX、KuCoin、BingX、Pionex、Crypto.com；PayPal、RedotPay、Wise、Revolut、Payoneer、Wirex、KAST；imToken、TokenPocket、Trust Wallet、MetaMask、SafePal、OneKey、Phantom、Rabby、TronLink。Binance Wallet、OKX Wallet 和 Bitget Wallet 并入所属交易所。


## 来源、许可及安全边界

平台与审核域名白名单：rules/finance_sources.json。每天从 MetaCubeX/meta-rules-dat 的 cryptocurrency、交易所、钱包、Wise、PayPal 规则，及 blackmatrix7/ios_rule_script 的 Crypto、Binance、PayPal _No_Resolve.yaml 拉取，按专项来源与综合来源分别筛选、去重并生成两个输出。来源见清单。

成熟专项来源完整同步 DOMAIN / DOMAIN-SUFFIX（包括上游归类的第三方依赖），综合来源仅保留已选服务的审核域名。新增社区专项来源使用独立 reviewed_domains 范围，范围外的候选项逐条记录并报警，不将来历不明的金融域名、通用 RPC/CDN/验证服务自动导入。范围内新增子域自动同步，不手写输出规则。社区规则不代表官方域名认证；不自动加入 IP、ASN、进程或 DOMAIN-KEYWORD。每个服务经过核对的官方主域名作为保底规则。对于只有主域名来源的平台，不承诺 App 的所有第三方请求均能命中；新增跨域后端必须核对归属才能进入白名单。

规则原作者：blackmatrix7 (GPL-2.0) 与 MetaCubeX (GPL-3.0)；版权归原作者。许可证副本见 licenses/ai-sync/GPL-2.0.txt 与 licenses/ai-sync/GPL-3.0.txt。

验证：PYTHONPATH=scripts python -m unittest discover -s tests -p 'test_sync_finance_rules.py' -v ，再运行 python scripts/sync_finance_rules.py 。下载/解析失败、输出不一致、总数或单源异常缩减时停止覆盖，无变化则不提交，提交前检查 main 是否变化。

## 客户端配置

Clash 增加一个 classical rule-provider 指向上述 YAML，并只引用一条 RULE-SET,Finance,你的稳定策略组。Surge 在 [Rule] 里引用 RULE-SET,https://raw.githubusercontent.com/yinyues2/surge/main/Finance.list,你的稳定策略组 。Finance 应在 Global/Final 等兜底规则之前；不要因切换不同国家节点而频繁改变金融 App 出口 IP。两仓库规则不会修改客户端 DNS 或其它策略组，且不能绕过服务的 KYC 和地区限制。

## 2026-12-04 新增专项来源

以下来源均已读取文件内容，采用可核查的域名事实，不视为金融平台官方背书。部分仓库未声明许可证；仅提取审核通过的域名事实，不复制其代码或说明文字。

| 平台 | 来源 | 审核范围 |
| --- | --- | --- |
| Bitget | [RkitBitget](https://github.com/lucere30/rkit/blob/main/lq/generated/bitget.list) | `bitget.com`、`bgstatic.com`、`bitkeep.com`、`gurenla.com`、`noxiaohao.com` |
| MEXC | [LeiyuMEXC](https://github.com/LeiyuG/Surge/blob/main/rules/Mexc.list) | `mexc.com`、`mexc.co`、`mexcsensors.com`、`mexc.fm` |
| MEXC | [NightyinMEXC](https://github.com/nightyin/rules/blob/main/mexc.list) | `mexc.com`、`mexc.co`、`mexc.fm`、`mexcsensors.com` |
| Pionex | [LeiyuPionex](https://github.com/LeiyuG/Surge/blob/main/rules/Pionex.list) | `pionex.com`、`picol.com` |
| CryptoCom | [HrulesCryptoCom](https://github.com/hcloudlab/Hrules/blob/main/mihomo/rules/crypto-com.yaml) | `crypto.com` |
| MetaMask | [LxpMetaMask](https://github.com/Lxp1986/rules-and-scripts/blob/master/surge/metamask/metamask.list) | `metamask.io`、`infura.io`、`infura-ipfs.io` |
| Phantom | [HrulesPhantom](https://github.com/hcloudlab/Hrules/blob/main/mihomo/rules/phantom.yaml) | `phantom.app`、`phantom.com` |
| TronLink | [RepczTronLink](https://github.com/Repcz/Tool/blob/X/Surge/Rules/TronLink.list) | `tronlink.org`、`tronlink-images.s3.us-east-2.amazonaws.com` |
| Revolut | [InamplaRevolut](https://github.com/Inampla/proxy-rules/blob/main/shadowrocket/rules/Revolut.list) | `revolut.com`、`revolut.me` |
| Payoneer | [HrulesPayoneer](https://github.com/hcloudlab/Hrules/blob/main/mihomo/rules/payoneer.yaml) | `payoneer.com`、`payoneer.com.cn` |

证据：Bitget Wallet 原 BitKeep 官方说明 https://web3.bitget.com/en/blog/articles/6708 ，Bitget 官网访问观测 https://urlscan.io/result/019adcd4-a985-723b-9468-c83840007f75 （依赖关系非所有权认证）；MEXC 区域域名 https://www.mexc.com/ai-instructions ；Pionex 引用 Picol 登录入口 https://whogetsmydata.com/scan/155743 ；MetaMask Infura 说明 https://support.metamask.io/more-web3/even-more/why-can-a-site-get-blocklisted/ ；Phantom https://phantom.com/terms ；Revolut https://help.revolut.com/help/transfers/payment-links/revolut-me-link/ ；Payoneer CN 域名登记 https://www.whois.com/whois/payoneer.com.cn 。历史或未能确认的可疑别名、任意公共 RPC、共享云服务和 IP 均不自动扩展。

blackmatrix7 原仓库已经归档，现有可读数据暂作历史基线，活跃来源继续提供更新。社区提到的 MagicRule 尚无法独立确认作者身份、稳定索引、再分发许可和可用访问额度，因此不自动调用。
