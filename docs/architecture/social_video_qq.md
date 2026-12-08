# QQ 小红书创作与完整视频学习

updated_at: 2026-09-11  
authority: canonical  
status: implemented / real acceptance in progress

## 实现与运行边界

正式实现位于 `partner/social_video/`，由 `partner/v2/__init__.py` 注册
`xhs_authoring` 和 `browser_video_learning`。旧 `~/partner_event_candidates`
是开发期隔离目录，生产源码不再依赖它；语音/下载依赖独立放在
`partner_workspace/tools/social_video_env`，ASR 模型在 `tools/whisper_models`。

两条链均经过 `QQ → PartnerApplicationService → 正常 inbox → BatchPlanner → Harness → handler`。
应用入口创建不可由模型构造的 intake 记录；规划器仅把该记录编译成单个有界 Event。
这些请求去掉 instance-native 续轮标记，不能变成账号自治运营或实验 Campaign。
原有普通请求的三遍意图理解不被绕过。

用户最新明确要求全程后台、静音、不抢焦点。专用 worker 因此强制 `headless=True` 和
`--mute-audio`，即使调用方传旧参数也不能开启可见窗口；媒体播放同时设置 muted/volume=0。
登录截图只通过 QQ 发给请求用户，不交给视觉模型；用户扫码后通过 QQ 恢复，浏览器不自行置前。
这与 ADR 0086 对既有生产共享 Edge 的后台限制一致，不读取/复制原有 profile。
视频与小红书使用两个独立 worker/profile，避免用户等待登录时页面被视频任务替换。

## QQ 操作

当前验收接在 01：

- `/小红书创作 选题或写作要求`
- 收到登录提示后，根据 QQ 登录二维码完成登录，回复 `/已登录 <run_id>`；不自动打开前台窗口。
- 草稿正文和配图均取得渠道发送 ACK 后，回复提示中的 `/批准发布 <run_id> <完整草稿hash>`。
- `/直接发布 <run_id>`：发起人明确授权该任务完成内容核对后直接试发，不再等待逐稿审批；授权仅绑定该 run 和原始任务参数。
- `/视频学习 https://视频网页地址`；直接分享受支持的视频站点链接也可识别。
- `/恢复视频 <run_id>` 恢复失败/阻塞任务，复用已完成的音轨和分段产物。

QQ 发起人的身份由可信入口绑定为摘要，不能由 event 参数覆盖。
批准必须匹配发起人、账号、草稿内容及配图 hash；过期、账号变化或图片变化必须重新审阅。
2026-09-11 用户已明确改为本次小红书试发无需人工审批。该授权单独保存为
`publish_authorization.json`，发布时记录 `publication_binding.json`；不能伪装成人工批准了具体草稿。
其他任务仍默认逐稿审批，未知发布结果仍禁止重试。

用户未提供配图时生成明确的文字排版封面，并作为同一草稿的一部分发送给用户审批。
该封面不是对本人历史视觉风格的实证复刻；真实内容/审美由用户审批把关。

## 状态及证据

状态位于 `partner_workspace/state/social_video/runs/<run_id>/`。
登录、审批以及站点网络风控等待归为 application `waiting_user`，不占项目执行槽。
审批/登录后的用户新消息承接同一 run_id，产生新的有界 Job，只有该 Job 拥有继续执行权。
每次有界事件都写 `social_workflow.md`，避免旧 Harness 的默认 Markdown 合同把等待误判为缺文件。
`outcomes/<request_id>.json` 供应用层投影，不把“已入队”当成送达。
类型化最终验收绑定可信 intake、发起人、真实终态和 QQ ACK；完整视频还核验音轨时长、分段时间轴及报告 hash。
通用意图扩写产生的额外文件名/三篇论文引用不能替代这个单视频任务的验收合同。

发布前持久化 `publishing`。只有点击后新增可见发布成功信号才可记为 `published`；
超时或进程中断记为 `publication_unknown`，禁止盲目重试，须人工在站点确认。
小红书真实编辑器选择器仍需完成登录后的实测；不能仅凭测试通过声称已发布。

## 完整视频学习的含义

1. yt-dlp 获取完整媒体；需要会话时使用专用 Edge 播放并从匹配目标 aweme ID 的
   页面状态/响应取出媒体地址。下载时长必须与实际播放器匹配。
2. ffprobe 验证视频轨与音轨，FFmpeg 解码整条音轨；时长不符或媒体缺音轨不能声称完成转录。
3. 本地 faster-whisper small（CPU int8）处理整个音轨，保存带时间戳与置信信息的
   `transcript.json` 和 `transcript.srt`。
4. 覆盖整个时间轴，每30秒一个块、每块六帧，直接从本地视频解码，不采集被登录浮层遮挡的网页画面。
5. 每块画面经视觉模型描述，全部对应转录片段进入综合推理。综合报告剥离模型推理标签，必须带完整结束标记；缺标记拒绝交付，可复用缓存重试。
6. 输出 `video_evidence.json`、分段证据、帧图集和 `notes.md`，通过真实 QQ 回调交付。

完整是指媒体、音轨及全部时间段都处理；视觉仍为最多5秒间隔的抽样，不保证捕获每个瞬时动作。
ASR/视觉可能出错，视频作者主张与客观事实分开记录。当前有界任务支持不超过1小时的非直播视频；
超限明确拒绝而非偷偷截取前段。DRM、真正的登录墙或不支持的播放器可能阻塞。

依赖官方说明：[yt-dlp](https://github.com/yt-dlp/yt-dlp)、[faster-whisper](https://github.com/SYSTRAN/faster-whisper)。

## 实机证据（持续补充）

- 01 已真实送达小红书登录提示，`state.social_video` 中记录渠道 ACK。
- 首次小红书等待被旧 Harness 判为缺 Markdown，保留该失败历史；已补真实状态产物并回归保护。
- 指定抖音视频 `7674466715505364275` 已获取 102,842,897-byte 完整媒体；
  视频 1093.659 秒，音轨 1093.6845 秒，799 个 ASR 片段。
- 曾识别出分享页中的2.6秒装饰动画，已拒绝把它当成目标视频；完整视频通过桌面目标页及 aweme ID 绑定获取。
- 已实测抖音登录浮层：通过真实关闭控件关闭，并核验浮层消失、1093.66秒视频实际播放及定位截图，`dismissed_login_prompt=true`。
- 01 曾被并行会话再次暂停，用户已协调将01保留给本对话；本轮不管理02–05或它们的子进程。
- 两个专用 Edge 实机均为 headless + mute，窗口句柄为0；未验证后台静音的旧 worker 会被 Bridge 拒绝操作。
- 小红书曾验证登录态，但恢复读取时站点返回 `IP存在风险 / 300012`，真实发布因网络风控阻塞，尚无草稿审批或发布成功。
- 全37段画面和799个音轨片段已完成；首份综合报告被截断，保留失败记录并新增完整结束检查。
- 2026-09-11 19:01 恢复验收通过：最终笔记7969字符，无推理标签，涵盖1060–1093秒结尾并完整结束；
  `text_d5292b3d64514f58` 获得 QQ `delivered=true/status=sent`。Task `6381ab42-e898-42e0-a0d5-6840b5a2e1de` 为 done，
  typed acceptance 核验音轨、完整分段轴、报告 hash、QQ ACK 均通过。

聚焦回归：`benchmark/test_social_video_integration.py`、`benchmark/social/test_social_video_workflows.py`，
以及 application、QQ目标/恢复、manual_stable 合同测试。

回归记录：后台浏览器、社交工作流、application/QQ/manual_stable 合同合计174项通过；
随后网络风控等待和截断拒绝的增量聚焦回归也通过。

本次直接试发实机仍返回站点网络限制300012，QQ等待提示已获
`text_4d880edb66d04297` 发送确认，未进入编辑器、未发布。
该轮同时暴露意图扩写把jpeg/jpg/png/webp四种格式都设为必需的旧Harness合同问题；
社交计划现显式使用状态回执文件合同，业务结果继续由类型化证据验收，保留失败历史。

2026-09-11 后续诊断修正：用户报告同机手动 Edge 可正常打开。只读检查确认 Mihomo 与
Meta Tunnel 网卡在线，Windows 系统代理开关为0（不能据此认定没有走代理）；
普通和专用 Edge 使用相同可执行文件，均无显式代理参数，普通 Default 配置未发现 proxy 权限扩展。
专用 Edge 为独立 profile/headless 会话，仍返回300012。尚未证明两者的实际出口一致，
也未确定会话或headless是否是触发因素；错误文案不再直接要求用户换网络。
