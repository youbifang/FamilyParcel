#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
parcel-hub —— 家庭取件码聚合服务（零第三方依赖）

职责：
  1. 接收各端上报的包裹快照，按 hub_key 去重合并（两人 / 多平台）
  2. 状态机推进：transit → delivering → arrived → picked / rejected
  3. 三种推送：新到件（即时）/ 每日 17:00 未取汇总 / 取件完成
  4. 推送走已有的 qq-bridge（POST /notify），不直接对接 QQ 开放平台

运行：
  python app.py --port 8790 --db data/hub.sqlite --config config.json

安全：
  - 所有写接口要求 X-Hub-Token
  - dry_run=true 时只打印不推送（默认，防误发）

v1.3.0（2026-10-25）——「已取」误报修复，见 CHANGELOG 常量：
  1. 撤销（unpick）同时把该件从「已取」合并推送队列里摘掉，不再推已撤销的件；
  2. 撤销后写 pick_override='arrived'，平台再报「已签收」也不自动翻回、不推送，
     需在网页点「恢复跟随平台」才重新跟随（否则撤销等于摆设，每轮都会重推）；
  3. 合并推送出队时按数据库现状二次复核，状态已不是 picked 的一律丢弃；
  4. 自动识别的那条「已取」推送附一句撤销入口提示。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from urllib import error, request
from . import auth as auth_mod
from . import db as db_mod
from .location import extract_location, normalize_package

HERE = Path(__file__).resolve().parent
VERSION = "4.8.1"
CHANGELOG = [
    ("4.8.1", "2026-12-05",
     "移动端排版精修：修复「我的群组」卡片群名被头像和共享开关挤压成竖排多行的问题（开关改为独占一行，群名允许正常换行）；电商平台「添加绑定」按钮窄屏折行；后台抓取器账号页「改名/已启用/删除」按钮被挤成竖排；前后台 .btn 全局加 white-space:nowrap，按钮文字不再折行、改为按钮整体换行。覆盖前台 6 页+后台 6 页、320/375px 真实数据渲染验证无挤压变形。"),
    ("4.8.1", "2026-12-05",
     "移动端适配：登录滑块固定 320px 宽曾撑破小屏手机卡片，导致输入框/按钮/滑块右侧被裁切；改为按可用宽度等比缩放，并把拖动坐标换算回原始坐标后再交后端校验。后台顶部 6 个标签页在小屏缩小间距与字号，320px 下全部可见无需横滑。覆盖前台 6 页+后台 6 页、320~768px 多机型验证无横向溢出。"),
    ("4.8.1", "2026-12-04",
     "安全加固：滑块验证码由服务端 Pillow 渲染成 PNG，答案不再明文写在 SVG 的 translate 属性里（此前解码图片即可绕过）；滑块校验增加单题 3 次、单 IP 每分钟 12 次限流；强制首次登录先改默认密码才能调用业务接口；Swagger/OpenAPI 默认关闭（FP_ENABLE_DOCS=1 开启）；补齐 CSP/HSTS/X-Frame-Options 等安全响应头；CORS 校验协议一致性；/health 与匿名 /me 不再暴露数据库路径和组长信息。"),
    ("4.8.1", "2026-12-04",
     "修复京东「一键切手机验证码登录」打开的仍是电脑版扫码页：目标改为真正的手机 H5 登录页 plugin.m.jd.com，并保持 CDP 手机 UA/视口会话存活（此前 detach 后覆盖被还原）。"),
    ("4.8.1", "2026-12-04",
     "取件卡片优化：未扫到取件码时可手动填写（待取显示「未获取到取件码」、已取显示「已取件」），扫到真实取件码后自动替换；卡片补充快递公司与运单号。"),
    ("4.8.1", "2026-12-04",
     "京东人工协助新增「手机验证码登录」：一键把协助画面切到京东手机 H5 登录页（自动覆盖手机 UA/视口），输入手机号收短信验证码登录，避开电脑版滑块；手机端登录落地页也纳入成功判定。"),
    ("4.8.1", "2026-12-04",
     "人工协助验证支持拖动滑块：画面上按住即可拖，真人式分步移动（按距离/耗时估算步数、带短停顿和轻微手抖），可过京东拼图/滑块验证。"),
    ("4.8.1", "2026-12-04",
     "修复京东扫码「没出二维码却直接绑定成功」：京东改从 passport 真实扫码页出码，" 
     "成功判定必须同时满足 cookie 指纹变化 + 订单页真校验，杜绝未扫码/匿名会话被写成已绑定；"
     "平台账号卡片可直接看到已识别的 Cookie 名称与脱敏值；取件卡片同时显示送达/签收日期，" 
     "已取件仍显示取件码（无码时回退运单号）。"),
    ("4.8.1", "2026-12-04",
     "平台登录过期提醒闭环：采集器每轮（默认 15 分钟）检测到登录态失效时，"
     "在该账号下明确提示「XX已过期，请重新扫码登录」，同时给账号主人写一条系统留言并按其配置的渠道（Bark/Telegram/企业微信/钉钉/Webhook/邮件）推送；"
     "同一账号同一平台当天只提醒一次，重新扫码或导入 Cookie 成功后自动重置，下次过期仍会提醒。"),
    ("4.8.1", "2026-12-04",
     "补充修复京东/拼多多扫码「已登录却绑定超时」：京东 2026-12 扫码改走 aq.jd.com 安全验证、不再下发 pt_key/pt_pin，"
     "旧登录判定永远为 False 导致扫码超时不保存登录态；现按「页面已跳到登录后业务页」兜底判定，"
     "并接受京东新版 cookie 组合（JSESSIONID+__jda）；拼多多不再因包裹页 phoneList 中间态误判失效。"),
    ("4.8.1", "2026-12-04",
     "补充修复自建 Bark 服务（含前置反代/CDN/WAF）推送一直失败：urllib 默认的 Python-urllib UA 被服务端拦截返回 403，"
     "官方 api.day.app 不受影响，表现为「自带服务器好使、自建服务器报发送失败」；现所有通知渠道统一带常见浏览器 UA，兼容自建与官方服务。"),
    ("4.8.1", "2026-12-04",
     "移除多余的「组长可管理组员」开关：组长角色默认即拥有本组成员的查看/剔除/邀请/转让权限，"
     "不再依赖管理员授权；删除前台重复的「成员管理」区块与相关错误提示，成员管理统一走「查看成员」。"),
    ("4.8.0", "2026-12-04",
     "修复组长转让时候选为空导致误撤销组长：空目标/非本组成员一律拒绝，前端无候选时禁用确认按钮；"
     "「组长可管理组员」默认开启（含老组升级）；群组成员列表展示头像。"),
    ("4.7.9", "2026-12-04",
     "修复组长转让时候选成员为空：下拉改为读取当前组成员，不再受「组员管理」开关与主组限制，"
     "自动排除自己、管理员和停用成员。"),
    ("4.7.8", "2026-12-04",
     "群组卡片新增「查看成员」：成员只读，组长/管理员可剔除组员；剔除需二次确认，"
     "对方的取件记录移回个人空间、组内看板不再显示且数据不删除，并通过通知渠道告知被剔除人。"),
    ("4.7.7", "2026-12-04",
     "前台改为准实时：每 6 秒静默刷新包裹、留言、待确认申请和角标，切回页面立即刷新；"
     "已读时间戳不再被轮询覆盖，停留在留言页时新留言自动已读，新内容到达给轻提示；"
     "入群结果通知改为发给真正需要知道的一方（申请入群发给申请人，个人码拉人发给邀请人），同意和拒绝都会推送。"),
    ("4.7.6", "2026-12-04",
     "个人通知渠道覆盖更多事件并统一去重：采集到新快递、群成员新录入取件码、留言、入群申请待确认、申请通过/拒绝、新成员加入、取件完成、超时未取都会按用户配置发送；"
     "同一事件同一用户只通知一次（无码到件与补出码也只算一件），重启后仍不会重复推送。"),
    ("4.7.5", "2026-12-04",
     "前台新增未读角标与动态提醒：新到包裹、新归档、待确认入群申请、未读留言都会在导航和页面顶部提示，点进对应栏目即视为已看；"
     "超时未取的红色角标会一直保留到包裹被标记为已取件；标记已取、撤销已取、关闭取件共享、设为私密、换绑账号、重新生成邀请码、处理入群申请、移除通知方式等均增加二次确认。"),
    ("4.7.4", "2026-12-04",
     "邀请体系改为双向确认：个人邀请码无需先入组即可生成，任何人都能生成并用于被群方拉入；"
     "凭群邀请码提交申请后由群方确认放行，凭个人邀请码拉人后由被拉者本人确认加入，两侧都可在「待我确认」处理；"
     "新增普通成员自助创建群组（创建后自动成为组长）。旧版扫码直接入组的接口保留兼容。"),
    ("4.7.3", "2026-12-04",
     "修复飞牛 / 单镜像部署下端口描述与实际不一致：后台「服务端口」只读展示真实外部访问端口（由安装向导或 Docker -p 映射决定），容器内固定 8793，不再允许无效修改和空重启；飞牛安装向导统一默认端口与提示文案，明确系统会自动检测端口占用；权限自检显示真实数据卷路径而不是旧源码部署路径。"),
    ("4.7.2", "2026-12-04",
     "快手 / 抖音 / 得物三个平台暂不启用：从前台入口、后台校验和采集任务列表中移除，采集器注册、解析器与相关配置以注释形式保留，后续成熟后可低成本恢复；采集器直接拒绝已停用平台的登录与 Cookie 导入，并修复未知平台任务被 running 状态覆盖、一直卡住的问题。"),
    ("4.7.1", "2026-12-04",
     "修复人工协助验证一直停在「正在连接采集器画面…」：旧截图接口 3 秒超时会被京东登录页拖垮且错误被吞掉，"
     "现改用 CDP 截屏并回退宽松超时，明确返回连接中/已就绪/失败原因；画面改 JPEG 且按时间戳增量传输，"
     "新任务会清空旧操作队列；找不到二维码的快手/抖音/得物等平台不再直接失败，转入人工协助画面由用户自行登录。"),
    ("4.7.0", "2026-12-04",
     "新增快手 / 抖音 / 得物三个电商平台：采集器各建抓取器（订单页 XHR 监听 + 新 parsers/social.py 保守解析取件码），支持扫码与 Cookie 导入；前台平台列表、名称、图标、手工录入与后台校验同步扩充为六平台。注意：三家页面结构会改版，解析规则集中在 social.py，拿到真实 dump 后可低成本细调。"),
    ("4.6.2", "2026-12-03",
     "修复 Bark 推送内容变成字面量 title/body：用户填了文档示例地址（含 /title/body 路径）时，Bark 服务端优先解析路径参数覆盖了正文，现统一剥离路径只保留 Key，正文走 JSON body；所有渠道改用 UTF-8 编码并补齐 charset，新增真实 payload 内容测试覆盖六个渠道。"),
    ("4.6.1", "2026-12-03",
     "修复个人邀请码「管理」按钮无反应（表单标识含连字符，hash 路由正则未放行）；"
     "修复通知方式点「+」后不显示配置表单；家人留言现在会按各自配置的通知渠道推送给接收人。"),
    ("4.6.0", "2026-12-03",
     "取消默认家庭（默认组）：自助注册的新成员默认没有家庭组，只有管理员能在后台新增成员时选择落到哪个组；"
     "未分组成员的取件码进入个人私有空间，仅本人可见，入组后原有私有件不会串组。"
     "邀请码入口拆分：群邀请码仍在「我的群组」，个人邀请码移到「个人中心 → 个人设置」。"),
    ("4.5.1", "2026-12-03",
     "Cookie 导入单独放宽到 120s，避免验证未完成被误报为采集器不可用；扫码新增「人工协助验证」，把容器浏览器实时画面和操作转发到前台，用户可自己完成滑块/语音/短信等安全验证后继续登录。"),
    ("4.5.0", "2026-12-03", "识别取件码时同步识别快递存放点：支持菜鸟驿站 / 菜鸟裹裹 / 兔喜 / 超市 / 便利店 / "
                            "取件点 / 代收点 / 自提点 / 快递柜 / 门卫等，淘宝、京东、拼多多与通用轨迹统一接入；"
                            "看板改显「存放点」并支持搜索，手录可填存放点，识别不准时可手动纠正；"
                            "到件提醒、未取汇总与超时提醒同步展示存放点。"),
    ("4.4.9", "2026-12-03", "设定服务默认端口 8793；后台「概览 → 服务端口」可修改绑定端口，"
                            "自动校验端口范围与占用、持久化到 data/server.port 并调度容器自动重启；"
                            "切换后同源不同端口仍可正常访问，端口文件权限异常给出飞牛路径与修复指引。"),
    ("4.4.8", "2026-12-03", "权限问题全链路提示：401/403 统一返回可执行指引，前后台自动弹窗；头像上传、目录迁移遇权限错误明确提示飞牛路径与修复步骤；"
                            "新增管理员权限自检页与启动日志自检，部署时即可发现目录权限问题。"),
    ("4.4.7", "2026-12-03", "上线用户头像体系：注册随机分配底色，未上传时按昵称首字生成默认头像；成员可上传自定义头像并恢复默认。" \
                            "头像存储路径由后台配置，修改时自动迁移已有文件；前台顶部与留言、后台成员与留言记录同步展示头像。" \
                            "留言多选复选框改为与头像垂直居中。"),
    ("4.4.6", "2026-12-03", "重做前台组内留言视觉：留言板标题区、独立搜索工具条、选中操作条与头像气泡式留言卡片；" \
                            "功能保持不变，减少按钮堆叠，统一间距与层级。"),
    ("4.4.5", "2026-12-03", "组内留言增加搜索、分页与多选清除显示：清除只隐藏成员前台列表，原始记录仍保留在数据库；" \
                            "全部已读改为按当前搜索 / 查看范围批量标记；后台新增留言页，支持按内容 / 人员 / 分组搜索、分页，" \
                            "并标识每条留言被哪些成员清除显示。"),
    ("4.4.4", "2026-12-03", "新增私密取件码：成员可把自己名下某一件设为私密，群成员看板与群通知均不再展示，" \
                            "本人仍可见并可随时恢复共享；管理员保留管理视角并带私密标识。"),
    ("4.4.3", "2026-12-03", "留言增加逐人已读状态：未读高亮、点击标记已读、支持批量已读，并修复切换查看范围后新留言不显示；"
                            "前台新增个人设置页，按后台开关开放用户名与密码修改；"
                            "个人通知扩展到 Telegram / 企业微信 / 钉钉，并保留逐渠道发送测试；统一全站按钮与头部控件样式。"),
    ("4.4.2", "2026-12-03", "分组切换改为即时联动：顶部查看范围换成自定义切换器，取件看板、平台账号与留言同步过滤；"
                            "开关与提示统一为乐观更新，慢网下先响应再保存，失败自动回滚；"
                            "管理员返回全量数据缓存，前后台切换无需等待网络。"),
    ("4.4.1", "2026-12-03", "第三方通知增加按渠道单独测试：Bark / 邮箱 / Webhook 可直接测试当前填写的配置；"
                            "后台新增 SMTP 配置测试；修复公网域名 URL 校验与后台 SMTP 设置未生效的问题。"),
    ("4.4.0", "2026-12-03", "取件码页新增统一搜索（取件码 / 状态 / 商品 / 平台）与分页；"
                            "成员可自行录入取件码（平台必选，含「其他」，商品名称选填）；"
                            "后台账号管理补充用户名与账号名，并增加搜索与分页。"),
    ("4.3.0", "2026-12-03", "数据库层重构为 SQLAlchemy 统一接入：业务 SQL 方言翻译 + 方言无关建表/迁移，"
                            "正式支持 SQLite / PostgreSQL / MySQL / MariaDB / SQL Server / Oracle；"
                            "新增数据库信息健康检查和跨库数据迁移工具。"),
    ("4.2.0", "2026-12-03", "修复后台资源路径 404 白屏；修复 Docker bind mount 下配置无法落盘导致"
                            "采集器账号丢失、电商平台绑定入口为空；管理员也有自己的绑定入口。"
                            "安全加固：后台专用登录接口（非管理员拒绝）、后台静态页服务端拦截、"
                            "二维码路径穿越与越权访问防护、滑块答案不再下发、登录失败爆破节流、"
                            "Webhook/Bark SSRF 与邮箱头注入防护、平台参数白名单。"),
    ("4.1.0", "2026-12-03", "家庭成员可自助管理电商平台：绑定、换绑、解绑自己名下平台账号；"
                            "组长可管理本组成员的平台绑定，管理员管理全部；"
                            "自助注册/邀请入组自动创建抓取器账号，解绑只清登录态、保留历史取件记录。"),
    ("4.0.0", "2026-12-03", "按思维导图补齐：一人可加入多个家庭组、群/个人邀请码（15 分钟刷新）、"
                            "退群保留数据与彻底销户、按组停止共享、组长转让与自动降级；"
                            "取件码新鲜度标识、Bark/邮箱/Webhook 超时提醒、组内单人/全体留言；"
                            "登录验证码与滑块开关、独立表单页；API 后端统一托管前后台实现单端口部署，"
                            "并预留 MySQL/Oracle 等数据库替换接口。"),
    ("3.1.0", "2026-12-03", "清理默认账号占位，绑定账号只来自管理员/组长创建的成员；"
                            "新增「组长」角色：管理员可在每个家庭指定主账号并开放组员管理权限，"
                            "组长只能管理本组成员，不能访问全局设置；前台视觉重做，移动端适配优化。"),
    ("3.0.0", "2026-12-03", "整体重构：FastAPI 独立后端 + React 前台 + React 独立后台，三项目完全隔离；"
                            "前后台通过 CORS 直接访问 API，页面全量响应式重设计。"),
    ("2.1.1", "2026-12-02", "修复动态按钮 onclick 参数未加引号导致所有列表按钮点击报 ReferenceError；"
                            "改用 data-* 事件委托，并补上管理端表单校验。"),
    ("2.1.0", "2026-12-02", "前后端分离：前端独立静态服务占 8790，后端只提供 API 占 8793，前端反向代理保持同源；"
                            "修复注册组列表为空、Cookie 经 URL 明文传输、未登录可导入 Cookie、"
                            "普通用户可读日志/管理接口、动态内容未转义、采集器不可达时看板空白等问题。"),
    ("2.0.0", "2026-12-02", "去掉访问令牌，改为用户名+密码登录。admin/admin/admin 初始管理员；"
                            "管理员可建组、建账号、开关注册/改密码/改用户名，并按组切换前台查看范围；"
                            "普通用户仅能看本组取件码、绑定自己账号。组内数据隔离。"),
    ("1.3.9", "2026-10-27", "撤掉新到件推送里的时间。试过改用 arrived_at，但平台页面不返回到站时间，"
                            "库里只有「第一次看到它到站」的时刻——登录态失效期间抓不到时，这个时间会比"
                            "真实到站晚好几天（实际踩到：10-25 到站、10-27 才抓到）。显示错的时间比不"
                            "显示更糟，所以恢复成 `📦 新到 N 件`；「在 Web 端点『标记已取』即可」这句仍不显示。"),
    ("1.3.8", "2026-10-27", "新到件推送：① 去掉「在 Web 端点『标记已取』即可」这句；② 时间改成**到站时间**"
                            "（事件里带上 arrived_at，平台给了用平台的，没给用库里「第一次看到它到站」的时刻），"
                            "不再用推送时刻；跨天的补上日期（「10-25 16时57分」），避免被误读成今天。"
                            "另：驿站解析不出来时，把原始轨迹登记到 state/unmatched_station.json 攒着人工确认"
                            "（用户要求「积累无法识别的询问我」），不再猜。"),
    ("1.3.7", "2026-10-27", "两件：① 新到件推送带上时间（`📦 10时06分新到 1 件`）；② 修「驿站未回传」——"
                            "韵达这类轨迹写成「【代收点】您的快件已暂存至 X，地址：Y」，地址不在任何括号里，"
                            "原来三层括号策略全抓空，现在补「暂存至/存放至…地址：」这一层（地址优先于店名），"
                            "并把候选外层的括号剥掉。"),
    ("1.3.6", "2026-10-27", "扫码绑定成功后立刻拉一次数据并推一条 QQ（含待取件数）。以前绑定成功只在"
                            "页面上把状态改成正常，既不推送也不抓取，用户要等下一轮定时任务（默认 30 "
                            "分钟）才看到新增包裹，看着像没生效。同时把登录告警状态记回 ok，否则下次真"
                            "失效会被 12h 冷却压掉。"),
    ("1.3.5", "2026-10-27", "修「拼多多重新扫码出不了码」：LOGIN_URLS 补 pdd 登录页（以前回落到包裹助手"
                            "业务页，页面里没有二维码，整页截图被当码发给用户）；_shot() 找不到二维码改抛 "
                            "QrNotFound、不再退回整页截图；force 时用干净会话打开登录页，避免残留 cookie "
                            "直接跳业务页。"),
    ("1.3.4", "2026-10-26", "修「APP 扫码绑定一律 400」：`_body()` 只认 Content-Length，"
                            "分块传输（chunked）或空 Content-Length 的 POST 一律被当成空 body，"
                            "于是 scan/start 回「缺少 account 或 platform」——已实测用 chunked 复现。"
                            "现在 `_body()` 支持 chunked，`scan/start` 同时接受 query 参数兜底"),
    ("1.3.3", "2026-10-26", "修「凭空多出一个账号」：DEFAULTS 里残留的 ta/对象 会被 load_config 合并进 owners，"
                            "每次启动都长回来（2026-10-26 用户报「只加过一个账号」）。另：无 device 字段的上报不再生成 "
                            "unknown 设备行、历史 unknown 行从设备列表隐藏；删除账号在 scrapers 侧不存在时也照样删 hub 侧台账"),
    ("1.3.2", "2026-10-26", "账号管理补齐：新增账号挪出折叠区（含 id 校验）、支持改显示名、支持停用/启用（停用后仍入库可在网页查，但不推手机）"),
    ("1.3.1", "2026-10-25", "写操作审计：pick/unpick/pick_follow 记录 UA+Referer+key（原日志只有 IP，公网入口下无法归因）"),
    ("1.3.0", "2026-10-25", "修复「已取」误报：撤销后仍推送、平台签收被反复翻回、手动标记无二次确认"),
    ("1.2.1", "2026-10-24", "取件码/驿站解析修复，已签收件也上报"),
]
DEFAULTS = {
    "dry_run": True,
    "token": "",
    # ⚠️ owners 的默认值只放「真正存在的账号」，不要放示例数据。
    # 这里以前是 {"wo": "我", "ta": "对象"}，而 load_config 对 dict 做的是 update 合并
    # —— 文件里没有 ta，默认值里的 ta 就永远留在内存配置里，于是「账号管理」里
    # 凭空多出一个谁都没加过的「对象」（2026-10-26 用户报「我记得只加过一个账号」）。
    # 真实账号只认 config 文件（与 scrapers 的 accounts 对齐），默认值不再掺示例。
    "owners": {},
    "qq_bridge": {"url": "http://127.0.0.1:8787/notify", "token": "", "target": "group"},
    "summary_at": "17:00",
    # 夜间免打扰：这段时间内不推手机通知，攒到 end 之后一起发
    "quiet_hours": {"start": "22:30", "end": "08:00"},
    "max_pickup_age_hours": 72,
    # scrapers 容器地址：Web 端的「绑定账号」靠它触发扫码
    "scrapers": {"url": "http://192.0.2.10:8791", "qr_token": ""},
}

# 表结构统一在 db.py 中以方言无关的方式定义，避免 SQLite DDL 散落在业务层。
ARRIVED = "arrived"
PICKED = "picked"
TERMINAL = {"picked", "rejected", "archived"}


# ---------------------------------------------------------------- 配置 / 工具
def load_config(path: str | None) -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    if path and Path(path).exists():
        with open(path, "r", encoding="utf-8") as f:
            user = json.load(f)
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    # 环境变量优先，方便容器部署
    if os.getenv("HUB_TOKEN"):
        cfg["token"] = os.environ["HUB_TOKEN"]
    if os.getenv("QQ_BRIDGE_URL"):
        cfg["qq_bridge"]["url"] = os.environ["QQ_BRIDGE_URL"]
    if os.getenv("QQ_BRIDGE_TOKEN"):
        cfg["qq_bridge"]["token"] = os.environ["QQ_BRIDGE_TOKEN"]
    if os.getenv("QQ_TARGET"):
        cfg["qq_bridge"]["target"] = os.environ["QQ_TARGET"]
    if os.getenv("HUB_DRY_RUN", "").lower() in ("1", "true", "yes"):
        cfg["dry_run"] = True
    return cfg


def pickup_label(code: str | None, tracking: str | None, *, no_code_text: str = "无码") -> str:
    """推送里「取件码」那一格的展示规则。

    有码 → 码；无码 → 运单号（否则只显示一个 —，根本认不出是哪一件）；
    两者都没有 → no_code_text。
    """
    code = (code or "").strip()
    if code:
        return code
    tr = (tracking or "").strip()
    if tr:
        return f"{tr}（{no_code_text}）"
    return no_code_text


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def short_time(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso).strftime("%m-%d %H:%M")
    except Exception:
        return iso


def arrived_stamp(iso: str | None) -> str:
    """把到站时间裁成推送文案：「16时57分」，跨天的补日期「10-25 16时57分」。

    目前**没有**被新到件推送使用（见 _notify_events 里的说明：平台不给到站时间）。
    留着是给「将来真的去开物流详情页抓时间」那天用的，别删。
    """
    if not iso:
        return ""
    try:
        d = datetime.fromisoformat(str(iso))
    except Exception:
        return ""
    if d.date() == datetime.now().astimezone().date():
        return d.strftime("%H时%M分")
    return d.strftime("%m-%d %H时%M分")


LOG_PATH = Path(os.getenv("HUB_LOG", str(HERE / "dump" / "hub.log")))
LOG_MAX_BYTES = 2 * 1024 * 1024
# 自动「已取」合并推送：最后一次状态变化后静默这么久再推（用户要求约 10 分钟）
PICK_BATCH_QUIET_SEC = 600
PICK_BATCH_TICK_SEC = 15


def _write_config_file(path: Path, text: str) -> None:
    """写配置文件：Docker 单文件 bind mount 不能 rename，失败时原地覆写。"""
    tmp = path.with_suffix(".json.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except OSError:
        try:
            path.write_text(text, encoding="utf-8")
        except OSError as exc:
            # 两种写法都失败时明确抛出，由 HTTP 层转成带路径的 403 提示。
            raise PermissionError(auth_mod.permission_hint(path, "写入配置")) from exc
        try:
            tmp.unlink()
        except OSError:
            pass


def log(msg: str) -> None:
    """写 dump/hub.log（同时 stdout）。fnOS 读不到容器日志，只能落盘 + Web 查看。"""
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > LOG_MAX_BYTES:
            os.replace(LOG_PATH, LOG_PATH.with_name(LOG_PATH.name + ".1"))
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError as exc:
        print(f"[permission] 日志写入失败：{auth_mod.permission_hint(LOG_PATH.parent, '写日志')}"
              f"（{type(exc).__name__}: {exc}）", flush=True)
    except Exception as exc:
        print(f"[error] 日志写入异常：{type(exc).__name__}: {exc}", flush=True)


def tail_log(n: int = 300, name: str | None = None) -> list[str]:
    """读取 dump/ 下的日志；name 限定在白名单内，避免任意文件读取。"""
    try:
        path = LOG_PATH.parent / name if name else LOG_PATH
        if name and name not in ("hub.log", "run.log", "bootstrap.log"):
            return [f"不支持的日志文件: {name}"]
        if not path.exists():
            return []
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 200_000))
            data = f.read().decode("utf-8", "ignore")
        return data.splitlines()[-n:]
    except Exception:
        return []


DEFER_PATH = Path(os.getenv("HUB_DEFER", str(HERE / "dump" / "deferred.json")))
_DEFER_LOCK = threading.Lock()


def _load_deferred() -> list:
    try:
        return json.loads(DEFER_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []


def _save_deferred(items: list) -> None:
    try:
        DEFER_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = DEFER_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(DEFER_PATH)
    except Exception:
        pass


def in_quiet_hours(cfg: dict, now: datetime | None = None) -> bool:
    qh = cfg.get("quiet_hours") or {}
    start = str(qh.get("start") or "").strip()
    end = str(qh.get("end") or "").strip()
    if not start or not end:
        return False
    cur = (now or datetime.now()).strftime("%H:%M")
    if start <= end:
        return start <= cur < end
    return cur >= start or cur < end


def push(cfg: dict, content: str, title: str = "", force: bool = False) -> bool:
    """调 qq-bridge；dry_run 只写日志不发送；夜间自动顺延到早上。"""
    if not force and in_quiet_hours(cfg):
        with _DEFER_LOCK:
            items = _load_deferred()
            items.append({"ts": datetime.now().strftime("%m-%d %H:%M"),
                          "title": title, "content": content})
            _save_deferred(items)
        log(f"[push] 夜间免打扰，「{title}」顺延到 {cfg['quiet_hours']['end']} 之后（队列 "
            f"{len(items)} 条）")
        return True
    if cfg["dry_run"] or not cfg["qq_bridge"]["url"]:
        log(f"[push] dry_run，未发送「{title}」：{content.replace(chr(10), ' / ')[:120]}")
        return True
    body = json.dumps({
        "target": cfg["qq_bridge"]["target"],
        "title": title,
        "content": content,
    }).encode("utf-8")
    req = request.Request(
        cfg["qq_bridge"]["url"], data=body, method="POST",
        headers={"Content-Type": "application/json",
                 "X-Bridge-Token": cfg["qq_bridge"]["token"]},
    )
    for attempt in range(3):
        try:
            with request.urlopen(req, timeout=10) as resp:
                ok = 200 <= resp.status < 300
                log(f"[push] 「{title}」→ {cfg['qq_bridge']['target']} HTTP {resp.status} "
                    f"{'成功' if ok else '失败'}")
                return ok
        except (error.URLError, error.HTTPError, TimeoutError) as exc:
            log(f"[push] 失败({attempt + 1}/3)「{title}」: {exc}")
            time.sleep(2 ** attempt)
    return False


# ---------------------------------------------------------------- 数据库操作
class Hub:
    def __init__(self, db_path: str, cfg: dict, config_path: str = ""):
        self.db = db_mod.open_db(db_path)
        db_mod.ensure_schema(self.db, db_mod.CORE_TABLES)
        self._migrate()
        self.db.commit()
        self.lock = threading.RLock()
        self.cfg = cfg
        self.config_path = config_path
        self.cfg.setdefault("owners", {})
        # 用户 / 组 / 会话 / 设置（与 packages 同一个关系库）
        self.auth = auth_mod.Auth(self.db, self.lock)
        self._backfill_groups()
        # 自动「已取」合并队列：key -> {code, station, owner}
        self._pick_q: dict[str, dict] = {}
        self._pick_last = 0.0
        self._pick_lock = threading.Lock()

    def _migrate(self) -> None:
        """就地补列（老库不需要手工 ALTER）。

        只做加列，不删不改历史数据；ALTER 在 SQLite 里是原子的，
        失败（比如列已存在）也只是跳过，不影响启动。
        """
        if not self.db.has_column("packages", "arrived_at_src"):
            try:
                self.db.add_column("packages", "arrived_at_src", length=32)
                # 老数据没有来源信息，一律按「首次发现」标，宁可保守不误导。
                self.db.execute("UPDATE packages SET arrived_at_src='first_seen' "
                                "WHERE arrived_at IS NOT NULL")
                print("[hub] 迁移：packages 追加 arrived_at_src 列", flush=True)
            except db_mod.DatabaseError as exc:
                print(f"[hub] 迁移失败（忽略）：{exc}", flush=True)

        # v1.3.0：人工撤销标记。老库同样只加列、不改历史行。
        if not self.db.has_column("packages", "pick_override"):
            try:
                self.db.add_column("packages", "pick_override", length=32)
                if not self.db.has_column("packages", "override_at"):
                    self.db.add_column("packages", "override_at", length=64)
                print("[hub] 迁移：packages 追加 pick_override/override_at 列", flush=True)
            except db_mod.DatabaseError as exc:
                print(f"[hub] 迁移失败（忽略）：{exc}", flush=True)

        # v4.0：owner_id 存登录账号 id，多组共享开关按它精确匹配。
        if not self.db.has_column("packages", "owner_id"):
            try:
                self.db.add_column("packages", "owner_id", length=64)
            except db_mod.DatabaseError as exc:
                print(f"[hub] 迁移 owner_id 失败（忽略）：{exc}", flush=True)

        # v4.4.4：私密件。老库补列，默认 0（全部按原样群里可见）。
        # 索引必须等列存在之后才能建，不能写进建表定义（老库在 ensure_schema 阶段就会失败）。
        if not self.db.has_column("packages", "hidden"):
            try:
                self.db.add_column("packages", "hidden", "bool", default=0)
                self.db.execute("UPDATE packages SET hidden=0 WHERE hidden IS NULL")
                print("[hub] 迁移：packages 追加 hidden 列（私密件）", flush=True)
            except db_mod.DatabaseError as exc:
                print(f"[hub] 迁移 hidden 失败（忽略）：{exc}", flush=True)
        if self.db.has_column("packages", "hidden") and not self.db.has_index("packages", "idx_packages_hidden"):
            try:
                self.db.execute("CREATE INDEX idx_packages_hidden ON packages(hidden,owner_id)")
                self.db.commit()
            except db_mod.DatabaseError as exc:
                print(f"[hub] 建私密件索引失败（忽略）：{exc}", flush=True)

        # v4.8.1：人工补填取件码（扫不到时兜底，扫到真实码后自动以真实码为准）。
        if not self.db.has_column("packages", "pickup_code_manual"):
            try:
                self.db.add_column("packages", "pickup_code_manual", length=255)
                print("[hub] 迁移：packages 追加 pickup_code_manual 列", flush=True)
            except db_mod.DatabaseError as exc:
                print(f"[hub] 迁移 pickup_code_manual 失败（忽略）：{exc}", flush=True)

        # v2.0：组归属。老数据按 owner 对应的用户所在组回填，没有用户的归 default。
        if not self.db.has_column("packages", "group_id"):
            try:
                self.db.add_column("packages", "group_id", length=64)
                # 这里 users 表还没建（_migrate 在 Auth 之前跑），先只置 default；
                # Auth 建表后由 _backfill_groups 按 owner 再精修一次。
                self.db.execute("UPDATE packages SET group_id='default' WHERE group_id IS NULL")
                print("[hub] 迁移：packages 追加 group_id 列（暂归 default）", flush=True)
            except db_mod.DatabaseError as exc:
                print(f"[hub] 迁移失败（忽略）：{exc}", flush=True)
        self.db.commit()

    def _backfill_groups(self) -> None:
        """Auth 建表后，把老数据按 owner 精确归组。"""
        try:
            users = {r["id"]: (r["group_id"] or "default")
                     for r in self.db.execute("SELECT id,group_id FROM users")}
            self.db.execute("UPDATE packages SET group_id='default' "
                            "WHERE group_id IS NULL OR group_id=''")
            for uid, gid in users.items():
                # owner 存的是显示名快照，也可能就是 id；两者都匹配
                label = (self.cfg.get("owners") or {}).get(uid, uid)
                self.db.execute("UPDATE packages SET group_id=?,owner_id=? "
                                "WHERE (owner=? OR owner=?) AND (group_id='default' OR group_id IS NULL)",
                                (gid, uid, uid, label))
                self.db.execute("UPDATE packages SET owner_id=? WHERE owner_id IS NULL AND owner=?",
                                (uid, label))
            self.db.commit()
        except Exception as exc:
            print(f"[hub] 组回填失败（忽略）：{exc}", flush=True)

    # ---- 上报
    def report(self, payload: dict) -> dict:
        # device 缺失时**不要**再落一个名叫 unknown 的设备行（2026-10-26 用户问
        # 「账号信息为什么还有个 unknown」）：那种行没有归属、没有件、删不掉，
        # 只是某次手工 curl 少传一个字段留下的垃圾。现在缺 device 就只入库、
        # 不建设备行；owner 依次退到 device_label → device → 「未知」。
        device = (payload.get("device") or "").strip()
        if device.lower() in ("unknown", "none", "null"):
            device = ""
        owner = self.cfg["owners"].get(device) or payload.get("device_label") or device or "未知"
        # 该账号所属组（看板按组隔离）。新成员默认没有家庭组：
        # 有组就落到该组共享；没组就落到本人的个人空间，既不会串组也不会丢件。
        user = self.auth.user(device) if device else None
        group_id = ((user["group_id"] if user else None)
                    or (auth_mod.self_gid(device) if device else "default"))
        pkgs = payload.get("packages") or []
        events: list[dict] = []

        with self.lock:
            if device:
                self.db.execute(
                    "INSERT INTO devices(device,label,last_seen) VALUES(?,?,?) "
                    "ON CONFLICT(device) DO UPDATE SET label=excluded.label,last_seen=excluded.last_seen",
                    (device, payload.get("device_label") or owner, now_iso()),
                )
            for p in pkgs:
                ev = self._upsert(owner, p, group_id=group_id, owner_id=device or None)
                if ev:
                    events.append(ev)
            if payload.get("snapshot"):
                # 只在「本次快照覆盖到的平台」范围内标 stale。
                # 否则同一 owner 下，一个平台的局部快照会把另一个平台的件误标 stale。
                plats = {str(p.get("platform") or "").lower() for p in pkgs}
                plats.discard("")
                # 端侧显式声明的平台范围优先（覆盖「本轮 0 件」的情况）
                for pz in payload.get("platforms") or []:
                    plats.add(str(pz).lower())
                if plats:
                    keys = [self._key(p) for p in pkgs]
                    if payload.get("platforms"):
                        # 带 platforms 的只有权威快照（抓取器 parse 成功才会带）。
                        # 权威快照里「不见了」= 已被取走，自动置 picked 并进合并队列。
                        self._auto_pick_missing(owner, keys, plats)
                    else:
                        self._mark_stale(owner, keys, plats)
            self.db.commit()

        summary = self.stats()
        plats_dbg = sorted(str(x) for x in (payload.get("platforms") or []))
        log(f"[report] {owner} {plats_dbg or '-'} {len(pkgs)} 件 "
            f"权威={bool(payload.get('platforms'))} 事件={len(events)}")
        if events:
            self._notify_events(events, summary)
        return {"ok": True, "events": events, **summary}

    def _key(self, p: dict) -> str:
        platform = (p.get("platform") or "unknown").lower()
        ident = (p.get("order_id") or p.get("tracking") or "").strip()
        if not ident:
            ident = (p.get("pickup_code") or "").strip() or "nokey"
        return f"{platform}:{ident}"

    def _upsert(self, owner: str, p: dict, group_id: str = "default",
                owner_id: str | None = None) -> dict | None:
        # 解析取件码的同时补齐存放点：菜鸟驿站 / 裹裹 / 超市 / 取件点 / 代收点等。
        # 采集器旧版本只传 station 甚至只传 track_raw，也能在这里兜住。
        p = normalize_package(p)
        key = self._key(p)
        row = self.db.execute("SELECT * FROM packages WHERE hub_key=?", (key,)).fetchone()
        status = (p.get("status") or "transit").lower()
        ts = now_iso()
        code = (p.get("pickup_code") or "").strip()
        # arrived_at_src 记录这个到件时间是「平台给的」还是「我们第一次看到它的时间」。
        # 分不清这两者，网页上的「到件时间」就会把「首次抓到的时刻」当成「驿站到站时刻」
        # （2026-10-24 那两件显示 20:13，实际前一天 18:48/19:05，差了 25 小时）。
        arrived_at = p.get("arrived_at")
        arrived_src = "platform" if arrived_at else ("first_seen" if status == ARRIVED else None)
        if not arrived_at and status == ARRIVED:
            arrived_at = ts
        picked_at = p.get("picked_at")

        if row is None:
            self.db.execute(
                "INSERT INTO packages(hub_key,owner,owner_id,platform,order_id,tracking,courier,pickup_code,"
                "station,location,goods,status,arrived_at,arrived_at_src,picked_at,first_seen,updated_at,group_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (key, owner, owner_id, p.get("platform"), p.get("order_id"), p.get("tracking"),
                 p.get("courier"), code, p.get("station"), p.get("location"), p.get("goods"),
                 status, arrived_at, arrived_src, picked_at, ts, ts, group_id),
            )
            if status == ARRIVED:
                # 首次到站就推送——**有码没码都要推**。
                # 以前只在有码时推，结果「驿站的件已到、但取件码还没回传」的那件
                # 静默入库、照样算进「未取件 N」，QQ 却只推了有码的那几件，
                # 用户看到的条数和网页对不上（2026-10-24 实际踩过）。
                #
                # ⚠️ notified_arrived 只给「有码」的那次置位：它表示「有码通知已发过」。
                # 无码时置位会让后面补推的那次判据失效——无码件本身也刷不出重复推送，
                # 因为推送条件里带了「有码」，所以这里不置位才是对的。
                if code:
                    self.db.execute("UPDATE packages SET notified_arrived=1 WHERE hub_key=?", (key,))
                return {"type": "arrived" if code else "arrived_nocode", "key": key,
                        "code": code, "owner": owner, "owner_id": owner_id,
                        "station": p.get("station"), "location": p.get("location"),
                        "goods": p.get("goods"),
                        "courier": p.get("courier"), "tracking": p.get("tracking"),
                        # 带上到站时间：推送里要显示「几点到站」而不是「几点推送」（v1.3.8）
                        "arrived_at": arrived_at}
            return None

        prev_status = row["status"]
        # 状态只能单向推进，避免同步抖动把已取翻回在途
        order = {"pendingShipment": 0, "transit": 1, "delivering": 2,
                 "arrived": 3, "picked": 4, "archived": 5, "rejected": 4}
        if order.get(status, 0) < order.get(prev_status, 0) and prev_status in TERMINAL:
            status = prev_status

        # ---- 人工撤销保护（v1.3.0）
        # 用户点过「撤销」，说明这件确实没取走；而平台侧仍可能一直报「已签收」
        # （PDD 的 status_type=500 是驿站/快递侧签收，不等于用户取件）。
        # 若继续跟随平台，撤销就成了摆设：下一轮权威快照把状态翻回 picked、
        # 再入队推一条「已取」，用户看到的还是同一条误报——2026-10-25 14:23
        # 那条「已取 1 件」正是这么来的（10-24 已推过，用户撤销，14:13 又翻回）。
        override = (row["pick_override"] or "") if "pick_override" in row.keys() else ""
        override_at = (row["override_at"] if "override_at" in row.keys() else None)
        suppressed = False
        if status == PICKED and override == ARRIVED:
            status = ARRIVED
            suppressed = True
        elif status == PICKED:
            # 真被取走（且没被撤销过）→ 保护标记没有意义了，清掉。
            override, override_at = None, None

        self.db.execute(
            "UPDATE packages SET owner=?,owner_id=COALESCE(?,owner_id),pickup_code=?,station=?,location=?,goods=?,courier=?,"
            "tracking=?,status=?,arrived_at=COALESCE(arrived_at,?),"
            # SET 里的表达式都读「更新前」的旧值：arrived_at 原本为空才写来源，
            # 否则保留第一次定下来的口径，别被后续轮次覆盖成 first_seen。
            "arrived_at_src=CASE WHEN arrived_at IS NULL THEN COALESCE(?,arrived_at_src) "
            "ELSE arrived_at_src END,"
            "picked_at=COALESCE(?,picked_at),pick_override=?,override_at=?,"
            "group_id=COALESCE(?,group_id),updated_at=? WHERE hub_key=?",
            (owner, owner_id, code or row["pickup_code"], p.get("station") or row["station"],
             p.get("location") or row["location"], p.get("goods") or row["goods"],
             p.get("courier") or row["courier"], p.get("tracking") or row["tracking"],
             status, arrived_at, arrived_src, picked_at,
             override, override_at, group_id, ts, key),
        )
        if suppressed:
            log(f"[auto-pick] {key} 平台仍报已签收，但已人工撤销 → 保持未取、不推送"
                f"（要重新跟随平台请在网页点「恢复跟随平台」）")
        # 首次拿到取件码 → 新件事件。
        # 判据用 notified_arrived 而不是 prev_status：
        #   · 先到站但还没出码，后来才出码 → 该推（prev_status 已是 arrived，用旧判据会漏推）
        #   · stale 后又同步到 → 不该重复推（notified_arrived 已置位）
        if status == ARRIVED and code and not row["notified_arrived"]:
            self.db.execute("UPDATE packages SET notified_arrived=1 WHERE hub_key=?", (key,))
            return {"type": "arrived", "key": key, "code": code, "owner": owner,
                    "owner_id": owner_id or row["owner_id"],
                    "station": p.get("station") or row["station"],
                    "location": p.get("location") or row.get("location") or row["station"],
                    "goods": p.get("goods") or row["goods"],
                    "courier": p.get("courier") or row["courier"],
                    # 这件可能早就到站、只是取件码晚拿到，用库里已有的到站时间
                    "arrived_at": row["arrived_at"]}
        # 变成已取：手动标记立即推；平台侧转为已签收则并入 10 分钟合并队列
        if status == PICKED and prev_status != PICKED:
            self.db.execute("UPDATE packages SET picked_at=COALESCE(picked_at,?),notified_picked=1 "
                            "WHERE hub_key=?", (now_iso(), key))
            if p.get("manual_pick"):
                return {"type": "picked", "key": key, "code": code or row["pickup_code"],
                        "tracking": p.get("tracking") or row["tracking"], "owner": owner,
                        "owner_id": owner_id or row["owner_id"]}
            self._queue_picked({
                "key": key,
                "code": code or row["pickup_code"] or "",
                "tracking": p.get("tracking") or row["tracking"] or "",
                "station": p.get("station") or row["station"] or "",
                "location": p.get("location") or row.get("location") or "",
                "owner": owner,
            })
            log(f"[auto-pick] {key} 平台状态转为已取（{code or row['pickup_code'] or '—'}），入队")
            return None
        return None

    def _mark_stale(self, owner: str, keys: list[str], plats: set[str]) -> None:
        """快照里没出现、但仍是 arrived 的，标 stale（不删除，供汇总提示）。

        plats 限定只动本次快照覆盖到的平台，避免一个平台的局部快照
        把同一 owner 下其他平台的件误标 stale。
        keys 为空表示「本次快照该平台 0 件」，此时该平台所有 arrived 都算过时。
        """
        if not plats:
            return
        pq = ",".join("?" * len(plats))
        if keys:
            q = ",".join("?" * len(keys))
            self.db.execute(
                f"UPDATE packages SET status='stale',updated_at=? "
                f"WHERE owner=? AND status='arrived' AND platform IN ({pq}) "
                f"AND hub_key NOT IN ({q})",
                (now_iso(), owner, *plats, *keys),
            )
        else:
            self.db.execute(
                f"UPDATE packages SET status='stale',updated_at=? "
                f"WHERE owner=? AND status='arrived' AND platform IN ({pq})",
                (now_iso(), owner, *plats),
            )

    def _auto_pick_missing(self, owner: str, keys: list[str], plats: set[str]) -> None:
        """权威快照里消失的 arrived 件 → 自动置 picked，进入 10 分钟合并队列。

        只在「权威快照」时调用：抓取器解析成功才会带 platforms，
        解析失败/登录失效不会走到这里，避免把「没抓到」当成「已取走」。
        """
        if not plats:
            return
        pq = ",".join("?" * len(plats))
        sql = (f"SELECT * FROM packages WHERE owner=? AND status='{ARRIVED}' "
               f"AND platform IN ({pq})")
        params: list = [owner, *plats]
        if keys:
            sql += f" AND hub_key NOT IN ({','.join('?' * len(keys))})"
            params += keys
        rows = self.db.execute(sql, params).fetchall()
        if not rows:
            return
        # 人工撤销过的件不参与「消失即已取」：用户已经明确说过没取，
        # 平台列表里查不到更可能是驿站侧出库/超时自动签收，不是本人取件。
        def _ov(r):
            return (r["pick_override"] or "") if "pick_override" in r.keys() else ""

        kept = [r for r in rows if not _ov(r)]
        skipped = [r for r in rows if _ov(r)]
        if skipped:
            log(f"[auto-pick] {len(skipped)} 件在快照里消失但已人工撤销 → 保持未取"
                f"（{', '.join((r['pickup_code'] or r['tracking'] or r['hub_key']) for r in skipped[:8])}）")
        rows = kept
        if not rows:
            return
        ts = now_iso()
        codes = []
        for r in rows:
            self.db.execute(
                "UPDATE packages SET status=?,picked_at=?,notified_picked=1,updated_at=? "
                "WHERE hub_key=?", (PICKED, ts, ts, r["hub_key"]))
            self._queue_picked({
                "key": r["hub_key"],
                "code": r["pickup_code"] or "",
                "tracking": r["tracking"] or "",
                "station": r["station"] or "",
                "location": r.get("location") or "",
                "owner": owner,
            })
            codes.append(r["pickup_code"] or r["tracking"] or r["hub_key"])
        log(f"[auto-pick] 快照里消失 {len(rows)} 件 → 已取（{', '.join(codes[:8])}），"
            f"{PICK_BATCH_QUIET_SEC // 60} 分钟后合并推送")

    def _queue_picked(self, item: dict) -> None:
        with self._pick_lock:
            self._pick_q[item["key"]] = item
            self._pick_last = time.time()

    def _pick_batch_loop(self) -> None:
        """后台线程：队列里最后一件变化后静默 10 分钟，统一推一条。"""
        while True:
            time.sleep(PICK_BATCH_TICK_SEC)
            try:
                with self._pick_lock:
                    if not self._pick_q:
                        continue
                    if time.time() - self._pick_last < PICK_BATCH_QUIET_SEC:
                        continue
                    items = list(self._pick_q.values())
                    self._pick_q.clear()
                self._flush_picked(items)
            except Exception as exc:
                log(f"[pick-batch] 异常：{type(exc).__name__}: {exc}")

    def _flush_picked(self, items: list[dict]) -> None:
        # 出队后、推送前按数据库现状再核一遍。
        # 队列和数据库是两套状态：用户在网页点了「撤销」只会改数据库，
        # 队列里那件如果照样推出去，用户看到的还是一条假的「已取」
        # ——2026-10-25 14:23 那条「已取 1 件」就是这么漏出去的。
        alive: list[dict] = []
        for it in items:
            row = self.db.execute("SELECT status FROM packages WHERE hub_key=?",
                                  (it["key"],)).fetchone()
            if row is not None and row["status"] == PICKED:
                alive.append(it)
            else:
                log(f"[pick-batch] 跳过 {it['key']}（当前状态={row['status'] if row else '不存在'}，"
                    f"不推送）")
        if not alive:
            log(f"[pick-batch] 队列 {len(items)} 件已全部撤销，本次不推送")
            return
        items = alive

        items.sort(key=lambda x: (x.get("station") or "", x.get("code") or ""))
        lines = [f"✅ 已取 {len(items)} 件"]
        for it in items[:12]:
            # 没有取件码的件（驿站没回传/第三方平台聚合来的）显示运单号，
            # 否则这里只能看到一个「—」，认不出取走的是哪一件。
            label = pickup_label(it.get("code"), it.get("tracking"))
            tail = "｜".join(x for x in (it.get("location") or it.get("station"), it.get("owner")) if x)
            lines.append(f"· {label}" + (f"  {tail}" if tail else ""))
        if len(items) > 12:
            lines.append(f"… 另有 {len(items) - 12} 件")
        remain = self.stats().get("arrived", 0)
        lines.append(f"还剩 {remain} 件未取")
        # 这条是平台「已签收」自动识别的，不等于本人取件（驿站代签/超时签收都会置成已签收）。
        # 给一个纠错入口，省得用户看到误报只能干瞪眼。
        lines.append("（自动识别，若非本人取件可在网页点「撤销」）")
        ok = push(self.cfg, "\n".join(lines), title="已取")
        log(f"[pick-batch] 推送 {len(items)} 件 → {'成功' if ok else '失败'}，剩余 {remain}")

    # ---- 手动标记已取（QQ 回执）
    def pick_by_code(self, code: str) -> dict | None:
        code = (code or "").strip()
        if not code:
            return None
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM packages WHERE pickup_code=? AND status IN ('arrived','stale') "
                "ORDER BY updated_at DESC LIMIT 1", (code,)).fetchone()
            if row is None:
                return None
            self.db.execute("UPDATE packages SET status=?,picked_at=?,pick_override=NULL,"
                            "override_at=NULL,updated_at=? WHERE hub_key=?",
                            (PICKED, now_iso(), now_iso(), row["hub_key"]))
            self.db.commit()
        summary = self.stats()
        ev = {"type": "picked", "key": row["hub_key"], "code": code,
              "tracking": row["tracking"], "owner": row["owner"],
              "owner_id": row["owner_id"]}
        self._notify_events([ev], summary)
        return ev

    def add_owner(self, aid: str, label: str) -> None:
        """新增账号到 owners 映射，并落盘（否则重启后 owner 又显示成 id）。"""
        aid = (aid or "").strip()
        if not aid:
            return
        self.cfg["owners"][aid] = (label or "").strip() or aid
        self._save_owners()

    def remove_owner(self, aid: str) -> None:
        aid = (aid or "").strip()
        if aid and aid in self.cfg["owners"]:
            self.cfg["owners"].pop(aid, None)
            # 删除时一并清掉停用标记：否则同 id 重新加回来会带着「已停用」静默生效，
            # 表现是「新账号的件永远不推」——很难查（v1.3.2）。
            dis = set(self.cfg.get("disabled_accounts") or [])
            if aid in dis:
                dis.discard(aid)
                self.cfg["disabled_accounts"] = sorted(dis)
                self._save_cfg("owners", "disabled_accounts")
                return
            self._save_owners()

    def _save_owners(self) -> None:
        """把 owners 写回配置文件。写失败只打印，不影响主流程。"""
        self._save_cfg("owners")

    # ---- 账号管理（v1.3.2）
    def account_state(self) -> list[dict]:
        """账号台账：id / 显示名 / 是否停用。Web 端「账号管理」卡片的数据源。"""
        dis = set(self.cfg.get("disabled_accounts") or [])
        return [{"id": k, "label": v, "disabled": k in dis}
                for k, v in sorted((self.cfg.get("owners") or {}).items())]

    def set_account_label(self, aid: str, label: str) -> tuple[bool, str]:
        """改显示名。

        只改 owners，不追溯历史：已入库的件 owner 存的是当时的显示名快照，
        这里跟着改会让历史推送、历史记录里的名字和当时发出去的对不上账。
        """
        aid = (aid or "").strip()
        label = (label or "").strip()
        owners = self.cfg.get("owners") or {}
        if not aid:
            return False, "缺少 id"
        if aid not in owners:
            return False, f"账号 {aid} 不存在"
        if not label:
            return False, "显示名不能为空"
        if len(label) > 16:
            return False, "显示名最长 16 个字符"
        if owners[aid] == label:
            return True, "未变化"
        self.cfg["owners"][aid] = label
        self._save_cfg("owners")
        return True, "已保存"

    def set_account_disabled(self, aid: str, disabled: bool) -> tuple[bool, str]:
        """停用 / 启用账号。

        停用后：该账号的件照样入库、网页照常可查，但不再推手机。
        「至少保留一个在用账号」是硬保护——全停用等于静默关掉整个推送通道。
        """
        aid = (aid or "").strip()
        owners = self.cfg.get("owners") or {}
        if not aid or aid not in owners:
            return False, f"账号 {aid or '(空)'} 不存在"
        dis = set(self.cfg.get("disabled_accounts") or [])
        if disabled:
            active = [k for k in owners if k not in dis]
            if aid not in dis and len(active) <= 1:
                return False, "至少要保留一个在用账号"
            dis.add(aid)
        else:
            dis.discard(aid)
        if sorted(dis) == sorted(self.cfg.get("disabled_accounts") or []):
            return True, "未变化"
        self.cfg["disabled_accounts"] = sorted(dis)
        self._save_cfg("disabled_accounts")
        return True, "已停用" if disabled else "已启用"

    def _save_cfg(self, *keys: str) -> None:
        """把若干配置键写回配置文件。写失败只打印，不影响主流程。"""
        path = getattr(self, "config_path", "")
        if not path or not Path(path).exists():
            return
        try:
            with self.lock:
                raw = json.loads(Path(path).read_text(encoding="utf-8"))
                for k in keys:
                    raw[k] = self.cfg[k]
                text = json.dumps(raw, ensure_ascii=False, indent=2)
                _write_config_file(Path(path), text)
            print(f"[hub] 配置已更新 {list(keys)}："
                  f"{ {k: self.cfg.get(k) for k in keys} }", flush=True)
        except Exception as exc:
            print(f"[hub] owners 落盘失败（本次运行内仍生效）：{exc}", flush=True)

    def set_push_target(self, target: str) -> str:
        """切换推送目标（me=私聊 / group=群聊），并写回配置文件。"""
        t = (target or "").strip().lower()
        if t not in ("me", "group"):
            return ""
        self.cfg.setdefault("qq_bridge", {})["target"] = t
        self._save_push_target()
        log(f"[push] 目标切换为 {t}（{'私聊' if t == 'me' else '群聊'}）")
        return t

    def _save_push_target(self) -> None:
        path = getattr(self, "config_path", "")
        if not path or not Path(path).exists():
            return
        try:
            with self.lock:
                raw = json.loads(Path(path).read_text(encoding="utf-8"))
                qb = raw.setdefault("qq_bridge", {})
                qb["target"] = self.cfg["qq_bridge"]["target"]
                _write_config_file(Path(path), json.dumps(raw, ensure_ascii=False, indent=2))
        except Exception as exc:
            log(f"[push] 目标落盘失败（本次运行内仍生效）：{exc}")

    def pick_by_key(self, key: str) -> dict | None:
        """按 hub_key 标记已取（Web 端用）。取件码可能重复，key 更精确。"""
        key = (key or "").strip()
        if not key:
            return None
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM packages WHERE hub_key=? AND status IN ('arrived','stale')",
                (key,)).fetchone()
            if row is None:
                return None
            self.db.execute(
                "UPDATE packages SET status=?,picked_at=COALESCE(picked_at,?),"
                "notified_picked=1,pick_override=NULL,override_at=NULL,updated_at=? "
                "WHERE hub_key=?",
                (PICKED, now_iso(), now_iso(), key))
            self.db.commit()
        summary = self.stats()
        log(f"[manual-pick] {key} 取件码={row['pickup_code'] or '—'} 由 Web 端标记已取")
        ev = {"type": "picked", "key": key, "code": row["pickup_code"],
              "tracking": row["tracking"], "owner": row["owner"],
              "owner_id": row["owner_id"]}
        self._notify_events([ev], summary)
        return ev

    def unpick_by_key(self, key: str) -> dict | None:
        """撤销「已取」：Web 端误点回滚用。不推送任何消息。

        v1.3.0 起做两件事，缺一条撤销就等于摆设：
          1. 把该件从「已取」合并推送队列里摘掉——否则 10 分钟后照样推一条「已取」；
          2. 打 pick_override='arrived'——否则下一轮权威快照把状态翻回 picked，
             又会重新入队重推（2026-10-25 14:23 的误报就是这么来的）。
        """
        key = (key or "").strip()
        if not key:
            return None
        with self.lock:
            row = self.db.execute("SELECT * FROM packages WHERE hub_key=?", (key,)).fetchone()
            if row is None or row["status"] not in ("picked", "stale", "arrived"):
                return None
            # 回到 arrived，但清掉「已推送过已取」的标记，
            # 这样若真被取走，平台再次同步时仍能正确落状态。
            self.db.execute(
                "UPDATE packages SET status=?,picked_at=NULL,notified_picked=0,"
                "pick_override=?,override_at=?,updated_at=? WHERE hub_key=?",
                (ARRIVED, ARRIVED, now_iso(), now_iso(), key))
            self.db.commit()
        with self._pick_lock:
            dropped = self._pick_q.pop(key, None)
        log(f"[unpick] {key} 撤销为未取"
            + ("，已从待推送队列移除" if dropped else "")
            + "；此后平台再报已签收不再自动翻回")
        return {"type": "unpicked", "key": key, "code": row["pickup_code"]}

    def follow_platform_by_key(self, key: str) -> dict | None:
        """解除「人工撤销」保护，重新跟随平台状态（下一次快照决定）。

        只清标记、不改当前状态：撤销是对的就不该被这条接口顺手判成已取，
        要标记已取请用 pick_by_key。
        """
        key = (key or "").strip()
        if not key:
            return None
        with self.lock:
            row = self.db.execute("SELECT * FROM packages WHERE hub_key=?", (key,)).fetchone()
            if row is None:
                return None
            self.db.execute(
                "UPDATE packages SET pick_override=NULL,override_at=NULL,updated_at=? "
                "WHERE hub_key=?", (now_iso(), key))
            self.db.commit()
        log(f"[follow] {key} 解除人工撤销保护，恢复跟随平台")
        return {"type": "follow", "key": key, "code": row["pickup_code"]}

    # ---- 查询（按组过滤）
    @staticmethod
    def _group_clause(groups: list[str] | None, col: str = "group_id",
                      viewer: str | None = None,
                      privacy_owner: str | None = None) -> tuple[str, list]:
        """返回 SQL 片段与参数。

        groups=None 表示管理员看全部；viewer 非 None 时叠加「该成员在该组已开启共享」。
        privacy_owner 非 None 时再叠加私密件过滤：hidden=1 的件只有归属账号本人可见。
        管理员不传 privacy_owner，保留管理视角（私密件带标识可见）。
        """
        if groups is None:
            return "1=1", []
        if not groups:
            return "0=1", []
        clause = f"({col} IN ({','.join('?' * len(groups))}) OR {col} IS NULL)"
        params = list(groups)
        if viewer:
            # 本人上报的件始终可见（含未加入任何组的个人空间），其余按成员共享开关过滤。
            clause += (" AND (owner_id IS NULL OR owner_id=? OR EXISTS (SELECT 1 FROM memberships m "
                       f"WHERE m.group_id=packages.group_id AND m.user_id=? AND m.share_enabled=1))")
            params.append(viewer)
            params.append(viewer)
        if privacy_owner:
            clause += " AND (hidden=0 OR owner_id=?)"
            params.append(privacy_owner)
        return clause, params

    def _decorate(self, row) -> dict:
        """给前端补上存放时长与新鲜度，样式不再靠前端猜。"""
        item = dict(row)
        # 老库/老上报只有 station，也按「存放点」统一暴露给前端。
        item["location"] = item.get("location") or item.get("station") or ""
        # 取件码优先用采集器扫到的真实值；没有时才用人工补填的兜底。
        # 这样「以后扫到了就替换、扫不到就不替换」，且空值不会把手动码清掉。
        scanned = str(item.get("pickup_code") or "").strip()
        manual = str(item.get("pickup_code_manual") or "").strip()
        item["pickup_code_manual"] = manual or None
        item["pickup_code_source"] = ("scanned" if scanned else
                                      ("manual" if manual else ""))
        item["pickup_code"] = scanned or manual or None
        item["age_hours"] = None
        item["freshness"] = ""
        if item.get("status") in ("arrived", "stale"):
            stamp = item.get("arrived_at") or item.get("first_seen")
            try:
                if stamp:
                    t = datetime.fromisoformat(str(stamp))
                    hours = max(0.0, (datetime.now().astimezone() - t).total_seconds() / 3600)
                    item["age_hours"] = round(hours, 1)
                    threshold = float(self.cfg.get("overdue_hours") or 72)
                    if hours < 24:
                        item["freshness"] = "new"
                    elif hours < threshold:
                        item["freshness"] = "aging"
                    else:
                        item["freshness"] = "overdue"
            except Exception:
                pass
        return item

    def arrived_list(self, groups: list[str] | None = None,
                     viewer: str | None = None,
                     privacy_owner: str | None = None) -> list[dict]:
        clause, params = self._group_clause(groups, viewer=viewer,
                                            privacy_owner=privacy_owner)
        rows = self.db.execute(
            f"SELECT * FROM packages WHERE status IN ('arrived','stale') AND {clause} "
            "ORDER BY arrived_at IS NULL, arrived_at", params
        ).fetchall()
        return [self._decorate(r) for r in rows]

    def all_list(self, limit: int = 1000, groups: list[str] | None = None,
                 viewer: str | None = None,
                 privacy_owner: str | None = None) -> list[dict]:
        """全量：未取 + 已取 + 在途，按更新时间倒序。"""
        clause, params = self._group_clause(groups, viewer=viewer,
                                            privacy_owner=privacy_owner)
        rows = self.db.execute(
            f"SELECT * FROM packages WHERE {clause} ORDER BY updated_at DESC LIMIT ?",
            [*params, limit]
        ).fetchall()
        return [self._decorate(r) for r in rows]

    def set_hidden(self, key: str, hidden: bool) -> bool:
        """标记/取消私密件。返回是否命中记录。"""
        with self.lock:
            cur = self.db.execute("UPDATE packages SET hidden=? WHERE hub_key=?",
                                  (1 if hidden else 0, key))
            self.db.commit()
            return bool(getattr(cur, "rowcount", 0))

    def add_manual_package(self, *, owner_id: str, owner: str, group_id: str,
                           platform: str, pickup_code: str, goods: str = "",
                           location: str = "") -> tuple[bool, str, dict | None]:
        """成员手工录入一件待取包裹（可附带存放点）。

        手工件走独立 hub_key 前缀，和采集器上报的数据不会互相覆盖；
        arrived_at_src 记为 platform，表示这是用户确认的真实到站，不当成「首次发现」。
        """
        key = f"manual:{uuid.uuid4().hex}"
        now = now_iso()
        place = extract_location(location) or (location or "").strip()
        try:
            with self.lock:
                self.db.execute(
                    "INSERT INTO packages(hub_key,owner,owner_id,platform,pickup_code,"
                    "station,location,goods,status,arrived_at,arrived_at_src,first_seen,updated_at,group_id) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (key, owner or "手动录入", owner_id or None, platform, pickup_code,
                     place or "手动录入", place or None, goods or None, ARRIVED,
                     now, "platform", now, now, group_id or "default"),
                )
                self.db.commit()
        except Exception as exc:
            log(f"[manual] 录入失败：{exc}")
            return False, "录入失败，请稍后重试", None
        return True, "已录入", {"key": key, "location": place}

    def set_location(self, key: str, location: str, *, actor_id: str,
                     is_admin: bool = False) -> tuple[bool, str]:
        """人工纠正存放点：只有该件归属人或管理员能改。"""
        key = (key or "").strip()
        place = extract_location(location) or (location or "").strip()
        if not key:
            return False, "缺少包裹标识"
        if not place:
            return False, "请填写存放点"
        if len(place) > 120:
            return False, "存放点最长 120 个字符"
        with self.lock:
            row = self.db.execute(
                "SELECT owner_id FROM packages WHERE hub_key=?", (key,)).fetchone()
            if row is None:
                return False, "包裹不存在"
            if not is_admin and row["owner_id"] != actor_id:
                return False, "只能修改自己名下包裹的存放点"
            self.db.execute(
                "UPDATE packages SET station=?,location=?,updated_at=? WHERE hub_key=?",
                (place, place, now_iso(), key))
            self.db.commit()
        log(f"[location] {key} 存放点改为 {place}（操作人 {actor_id}）")
        return True, "存放点已更新"

    def set_pickup_code(self, key: str, code: str, *, actor_id: str,
                        is_admin: bool = False) -> tuple[bool, str]:
        """人工补填取件码：只有该件归属人或管理员能改。

        手动值独立存列，不写 pickup_code——采集器以后扫到真实取件码会自动
        覆盖显示；扫不到时继续显示手动值，空上报也不会把它清掉。
        """
        key = (key or "").strip()
        code = (code or "").strip()
        if not key:
            return False, "缺少包裹标识"
        if len(code) > 64:
            return False, "取件码最长 64 个字符"
        with self.lock:
            row = self.db.execute(
                "SELECT owner_id FROM packages WHERE hub_key=?", (key,)).fetchone()
            if row is None:
                return False, "包裹不存在"
            if not is_admin and row["owner_id"] != actor_id:
                return False, "只能修改自己名下包裹的取件码"
            self.db.execute(
                "UPDATE packages SET pickup_code_manual=?,updated_at=? WHERE hub_key=?",
                (code or None, now_iso(), key))
            self.db.commit()
        log(f"[pickup-code] {key} 手动取件码改为 {code or '（清除）'}（操作人 {actor_id}）")
        return True, ("取件码已更新，扫到真实取件码后会自动替换"
                      if code else "已清除手动填写的取件码")

    def device_list(self) -> list[dict]:
        """各账号（设备）的上报情况，供 Web 端展示。"""
        rows = self.db.execute(
            "SELECT device,label,last_seen FROM devices ORDER BY device"
        ).fetchall()
        _dis = set(self.cfg.get("disabled_accounts") or [])
        out = []
        for r in rows:
            # 历史遗留的 unknown / 空设备行不展示（v1.3.3）。
            # 它们来自早期「上报没带 device」的手工调用，没有归属、没有件，
            # 留在列表里只会让人问「这个 unknown 是什么」。数据不删，只是不再出现。
            if not (r["device"] or "").strip() or (r["device"] or "").strip().lower() == "unknown":
                continue
            cnt = self.db.execute(
                "SELECT COUNT(*) c FROM packages WHERE owner=? AND status IN ('arrived','stale')",
                (self.cfg["owners"].get(r["device"], r["label"] or r["device"]),),
            ).fetchone()
            total = self.db.execute(
                "SELECT COUNT(*) c FROM packages WHERE owner=?",
                (self.cfg["owners"].get(r["device"], r["label"] or r["device"]),),
            ).fetchone()
            out.append({
                "device": r["device"],
                "label": r["label"] or r["device"],
                "last_seen": r["last_seen"],
                "arrived": cnt["c"] if cnt else 0,
                "total": total["c"] if total else 0,
                "disabled": r["device"] in _dis,
            })
        return out

    def stats(self, groups: list[str] | None = None) -> dict:
        clause, params = self._group_clause(groups)
        rows = self.db.execute(
            f"SELECT status,COUNT(*) c FROM packages WHERE {clause} GROUP BY status", params
        ).fetchall()
        by = {r["status"]: r["c"] for r in rows}
        return {"total": sum(by.values()), "arrived": by.get("arrived", 0) + by.get("stale", 0),
                "in_transit": by.get("transit", 0) + by.get("delivering", 0)}

    # ---- 推送编排
    def _notify_events(self, events: list[dict], summary: dict) -> None:
        # 私密件不进群通知（v4.4.4）：群里看不到，群机器人也不该播报取件码。
        # 事件本身不带 hidden，按 hub_key 回查当前库里的状态。
        hidden_keys = {r["hub_key"] for r in self.db.execute(
            "SELECT hub_key FROM packages WHERE hidden=1")}
        if hidden_keys:
            events = [e for e in events if e.get("key") not in hidden_keys]
            if not events:
                return
        # 停用账号的件只入库、不推手机（v1.3.2）。
        # 用 owners 的显示名匹配：events 里的 owner 是入库时写死的显示名快照。
        _dis = set(self.cfg.get("disabled_accounts") or [])
        if _dis:
            _dis_labels = {(self.cfg.get("owners") or {}).get(a, a) for a in _dis}
            events = [e for e in events if (e.get("owner") or "") not in _dis_labels]
            if not events:
                log("[push] 本批事件都来自已停用账号，跳过推送")
                return
        # arrived 与 arrived_nocode 合在一起数，条数才对得上网页上的「未取件 N」。
        arrived = [e for e in events if e["type"] in ("arrived", "arrived_nocode")]
        picked = [e for e in events if e["type"] == "picked"]

        if arrived:
            nocode = [e for e in arrived if not e.get("code")]
            # 不显示时间（2026-10-27 决定）：平台页面不给到站时间，库里只有
            # 「第一次看到它到站」的时刻——登录态失效期间抓不到时，这个时间会比
            # 真实到站晚好几天（实际踩到：10-25 到站、10-27 才抓到）。
            # 显示一个错的时间比不显示更糟，真值要开物流详情页才有，代价不值当。
            head = f"📦 新到 {len(arrived)} 件"
            if nocode:
                head += f"（{len(nocode)} 件待出码）"
            lines = [head]
            for e in arrived:
                # 无码件的「码」位置直接放运单号：只写「待出码」用户没法到驿站核对。
                bits = [e.get("location") or e.get("station") or "存放点未回传",
                        pickup_label(e.get("code"), e.get("tracking"), no_code_text="待出码")]
                tail = "｜".join(x for x in (e.get("owner"), e.get("courier"), e.get("goods")) if x)
                line = "· " + "  ".join(bits) + (f"  {tail}" if tail else "")
                lines.append(line)
            if nocode:
                lines.append("「待出码」= 驿站还没把取件码回传，出码后会再提醒")
            push(self.cfg, "\n".join(lines), title="新到件")

            # 个人通知渠道：每件只发一次。无码到件和后来补出码共用
            # arrive:<hub_key> 这个事件键，后一次不会重复打扰用户。
            from . import notify
            live_cfg = notify.config_with_auth(self.cfg, self.auth)
            for e in arrived:
                uid = e.get("owner_id")
                if not uid or not self.auth.user(uid):
                    continue
                place = e.get("location") or e.get("station") or "存放点未回传"
                code = pickup_label(e.get("code"), e.get("tracking"), no_code_text="待出码")
                bits = [code, place]
                if e.get("goods"):
                    bits.append(str(e["goods"]))
                try:
                    notify.notify_once(self.db, live_cfg, self.auth,
                                       f"arrive:{e['key']}", uid,
                                       "📦 新到 1 件\n" + " · ".join(bits),
                                       title="新到件提醒")
                except Exception as exc:
                    log(f"[notify] 到件通知 {uid}/{e['key']} 失败: {type(exc).__name__}: {exc}")

        if picked:
            lines = ["✅ 已取"]
            for e in picked:
                lines.append(f"· {pickup_label(e.get('code'), e.get('tracking'))}"
                             f"（{e.get('owner')}）")
            lines.append(f"还剩 {summary.get('arrived', 0)} 件未取")
            push(self.cfg, "\n".join(lines), title="取件完成")

            from . import notify
            live_cfg = notify.config_with_auth(self.cfg, self.auth)
            for e in picked:
                uid = e.get("owner_id")
                if not uid or not self.auth.user(uid):
                    continue
                label = pickup_label(e.get("code"), e.get("tracking"))
                try:
                    notify.notify_once(self.db, live_cfg, self.auth,
                                       f"picked:{e['key']}", uid,
                                       f"✅ 已取：{label}\n还剩 {summary.get('arrived', 0)} 件未取",
                                       title="取件完成")
                except Exception as exc:
                    log(f"[notify] 取件通知 {uid}/{e['key']} 失败: {type(exc).__name__}: {exc}")

    def daily_summary(self) -> None:
        # 汇总也发到群里，同样排除私密件。
        rows = [r for r in self.arrived_list() if not r.get("hidden")]
        if not rows:
            return
        lines = [f"📋 {self.cfg['summary_at']} 未取汇总 · 共 {len(rows)} 件"]
        estimated = False
        for i, r in enumerate(rows, 1):
            parts = [pickup_label(r["pickup_code"], r["tracking"], no_code_text="待出码"),
                     (r.get("location") or r["station"]) or "存放点未回传", r["owner"]]
            if r["courier"]:
                parts.append(r["courier"])
            line = f"{i}) " + "  ".join(str(x) for x in parts if x)
            mark = ""
            try:
                if (r["arrived_at_src"] or "") == "first_seen":
                    mark, estimated = "*", True
            except (IndexError, KeyError):
                pass
            line += f"（{short_time(r['arrived_at'])} 到{mark}）"
            if r["status"] == "stale":
                line += " ⚠️本次未同步到"
            lines.append(line)
        if estimated:
            lines.append("* 时间为首次抓到的时刻，非驿站回传的到站时间")
        lines.append("在 Web 端点「标记已取」即可（取走后也会自动识别）")
        push(self.cfg, "\n".join(lines), title="未取汇总")


def deferred_loop(cfg: dict) -> None:
    """免打扰结束后，把夜里攒下的消息合并成一条发出去。"""
    while True:
        time.sleep(30)
        try:
            if in_quiet_hours(cfg):
                continue
            with _DEFER_LOCK:
                items = _load_deferred()
                if not items:
                    continue
                _save_deferred([])
            lines = [f"🌙 夜间顺延 {len(items)} 条（{cfg['quiet_hours']['start']}-"
                     f"{cfg['quiet_hours']['end']} 免打扰）"]
            for it in items:
                lines.append(f"\n—— {it['ts']} {it['title']}\n{it['content']}")
            push(cfg, "\n".join(lines)[:1500], title="夜间消息", force=True)
            log(f"[push] 夜间顺延 {len(items)} 条已发出")
        except Exception as exc:
            log(f"[defer] 异常：{type(exc).__name__}: {exc}")


# ---------------------------------------------------------------- 超时提醒
def overdue_loop(hub: Hub, cfg: dict) -> None:
    """每 10 分钟检查一次滞留件，按成员自己勾选的渠道提醒（每件只提醒一次）。"""
    from . import notify

    while True:
        time.sleep(600)
        try:
            live_cfg = notify.config_with_auth(cfg, hub.auth)
            threshold = float(live_cfg.get("overdue_hours") or 72)
            rows = hub.db.execute(
                "SELECT * FROM packages WHERE status IN ('arrived','stale')"
            ).fetchall()
            now = datetime.now().astimezone()
            for r in rows:
                stamp = r["arrived_at"] or r["first_seen"]
                if not stamp:
                    continue
                try:
                    hours = (now - datetime.fromisoformat(str(stamp))).total_seconds() / 3600
                except Exception:
                    continue
                if hours < threshold:
                    continue
                key = f"overdue:{r['hub_key']}"
                sent = hub.db.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
                if sent:
                    continue
                uid = r["owner_id"]
                if not uid or not hub.auth.user(uid):
                    continue
                text = (f"⚠️ 取件码已滞留 {int(hours)} 小时\n"
                        f"{r['pickup_code'] or '待出码'} · "
                        f"{(r.get('location') or r['station']) or '存放点未回传'}"
                        f" · {r['owner']}")
                notify.notify_user(live_cfg, hub.auth, uid, text, title="超时未取提醒",
                                   overdue_only=True)
                hub.db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (key, now_iso()))
                hub.db.commit()
        except Exception as exc:
            log(f"[overdue] 异常: {type(exc).__name__}: {exc}")


# ---------------------------------------------------------------- 定时汇总
def summary_loop(hub: Hub, cfg: dict) -> None:
    hh, mm = (cfg.get("summary_at") or "17:00").split(":")
    target = (int(hh), int(mm))
    fired = ""
    while True:
        now = datetime.now()
        stamp = now.strftime("%Y-%m-%d")
        if (now.hour, now.minute) == target and fired != stamp:
            fired = stamp
            try:
                hub.daily_summary()
                log("[summary] 已执行 17:00 汇总")
            except Exception as exc:
                log(f"[summary] 失败: {type(exc).__name__}: {exc}")
        time.sleep(20)


