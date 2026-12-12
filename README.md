# 片荒克星 · 本地工作流

在此目录打开 PowerShell。需要 Windows、Python 3.10+、ffmpeg 和 ffprobe（可从 PATH 调用）。Python 无第三方依赖。

## 先看演示

    python workflow.py --demo submit --annotated example.txt
    python workflow.py --demo run
    python workflow.py --demo status

打开 demo-output 中任一镜头文件夹。card.json 是镜头单，video.mp4 是可播放的测试图，review.json 是明确标注的占位报告。演示不联网、不评分。重复提交同一脚本不会重复排队。正式数据在独立的 output 目录。

## 老登如何定镜

输入采用 UTF-8 文本，空行分镜，每段正文后可跟一行 @ 加 JSON，指定 seconds 和 direction。参见 example.txt。未指定时使用 4 秒和固定的默认镜头要求。当前按作者分段裁剪、编号并冻结镜头单，不会自行改写剧情。要同一镜头的两个候选版本，提交时加 --versions 2。

## 正式生成与品鉴

视频和图片由 dreamina_adapter.py 直接调用已登录的 dreamina-canvas（即梦）生成，不经过模型转述。老子（`gpt-6.2-astra`，推理强度 `low`）只在任务暂停时介入。

1. config.json 的 generator_argv 和 image_argv 已指向 dreamina_adapter.py。首次使用前在 dreamina 一栏填三项：ratio（画幅，如 "9:16"）、video_credits_per_second（视频每秒积分上限）、image_credit_ceiling（单张图片积分上限）。未填时任务直接暂停，不提交、不扣费。填 0 可只询价，status 会显示这次需要多少积分。模型和清晰度也在这一栏改。首帧和设定图可以分开设：keyframe_model、keyframe_resolution、keyframe_credit_ceiling 只管首帧，ref_ 开头的同名三项只管设定图，不填的沿用 image_ 开头的通用值。换用其他生成工具时改这两个命令数组，接口见“生成器接口”。时长容差为 0.15 秒或 3%，取较大者。
2. 填写 vertex_project，配置具备 Vertex 调用权限的 Google Cloud 应用默认凭据（gcloud auth application-default login），或临时设置 VERTEX_ACCESS_TOKEN。启用正式品鉴会将视频、设定图、首帧和镜头单发送至所配置的 Google Vertex 项目，可能计费。请核对账户的模型权限、地区和额度。默认模型 gemini-4-neon，未自动降级。仅实现 Vertex 路线。
3. 提交后启动常驻处理。在另一个窗口可继续投料或查看状态。

    python workflow.py submit --annotated example.txt --versions 2
    python workflow.py run --watch
    python workflow.py status

老子和中子独立取单。Ctrl+C 停止接新单，已开始的任务会等待完成或超时。重新运行会从 SQLite 队列继续。没有设置开机自启，电脑需保持唤醒。单次清空当前可执行任务可用 run，不会等待延迟重试。

## 连贯与并发

章节定稿（handoff.json，format 2）不再一镜一生成，而是按依赖分四层排队。

1. 设定图。设定表（style、cast、scenes）按小说保存在 bible/小说名/bible.json，只增不改。每个人物、道具、场景出一张设定图，核对通过后锁定为 bible/小说名/refs/名字.png，后续章节直接复用。想用自己的图，提前把同名 PNG 放进去；不满意某张图，删掉它，下次定稿入队时会重新生成。小说名取 chapters 下的子目录名，直接放在 chapters 里的章节归入 default。
2. 首帧。同一场景里时间和动作相连的镜头合并为一个连续段。每段先出一张开场画面，以设定图为参考。首帧来自图像模型，不截上一条视频的尾帧，所以各段互不等待。
3. 视频。一个连续段只调用一次生成。提示词由程序拼装：画风、场景和出镜者的固定外观逐字取自设定表，每个镜头前写明“画面中”有谁。段长上限为 max_segment_seconds（默认 15 秒），不足 4 秒按 4 秒生成。段内每镜至少占 min_shot_seconds（默认 1 秒）；镜头切得太密、模型漏镜时，调低前者或调高后者。
4. 品鉴。中子逐段核对各镜实际出现的时间、人物是否与设定图一致、结尾能否接上下一段的首帧。结论为建议重生、人物不一致或接不上时，在该段抽卡额度内自动再抽一版，相邻段不受影响；auto_redraw 设为 false 可关闭自动重抽，只留结论。每段当前最好的一版记在 output/项目名-picks.json，含各镜实际起止秒数，供小子取用。

并发数在 config.json 调整：generate_concurrency（视频，默认 3）、image_concurrency（图片，默认 4）、review_concurrency（品鉴，默认 2）。超出的任务排队。status 会列出每个任务在等哪个依赖。reference_images 设为 false 时只用文字设定，不出图。

定稿时程序逐镜校验，不通过则退回 Fable 改一次，仍不通过就不交付，问题记在 final-prompts-lint.json。校验内容：出镜者的名字必须写在画面描述里；“她、他、它”不得出现在名字之前；不得写“上一镜、镜4、同上、沿用”这类跨镜引用；声明为空镜的画面里不得出现人称和身体部位。

## 生成器接口

命令数组里可用的占位符：{job} 为任务单 job.json，{output} 为目标文件，{python} 为当前解释器，{root} 为本目录。旧的 {card} 和 {video_prompt} 仍可用，但带参考图的任务必须用 {job}。

job.json 的字段：kind（video、keyframe 或 ref）、prompt、seconds、refs（每项含 name、role、path）、first_frame、output、state。prompt 里的 {{ref:名字}} 标出参考图的位置，由 continuity.bind 替换成生成工具自己的引用写法；没有对应参考图的名字会连同“（参考图 …）”一起去掉。图片任务须输出 PNG。

退出码 0 为成功。10 表示需要人处理，任务立即暂停，不再自动重试；此时若 state 指向的 pending.json 不存在，说明没有提交，本次抽卡额度退回。其他非零值按失败重试。pending.json 存在表示已有一次提交在途，下次调用只续查，不扣新的额度。

## 品鉴交接与异常处理

正式品鉴单包含镜头单、视频文件名、模型名、三项得分、总分、结论和带秒数的证据。分项上限为 60、25、15。程序检查分数和时间区间后写入。对单镜任务，建议重生仅是结论，不会自动重生、删除或剪辑；连续段的自动重抽见“连贯与并发”。

每个阶段最多自动尝试三次，失败原因见 status。修复配置后运行 python workflow.py retry 任务ID，再运行处理程序；retry all 会把所有暂停的任务一起重新排队。单个任务暂停不会挡住其他任务。任务暂停在 held_generate 时，status 会写明原因，例如积分上限不足或即梦登录失效；若提示提交状态不明，先按提示到画布确认，再决定是否删除该任务目录下的 pending.json。强制关机可能导致未完成的远程请求再次执行，不能保证只有一次计费。超过 15 MiB 的视频会先转成 480p 小样再送审。没有自动监控额度、磁盘或系统级重启。
## 每镜抽卡上限

在镜头参数行加入 `"max_draws":3`，或在 submit 时使用 --max-draws 3 给所有未单独设置的镜头指定上限。--versions 是希望得到的候选数量，max_draws 是该镜头所有版本共享的生成调用上限。不指定上限时老登根据正文、镜头要求和时长估算难度。未命中规则为简单（1 次），命中一类为中等（2 次），两类以上为困难（4 次）。card.json 的 draw_assessment 记录理由。已锁定的额度不会因规则更新而改变。默认只请求一版，成功即停。上限为 0 时跳过该镜头。生成器每次调用只应提交一条，不得在适配器内部再次提交。调用前持久扣一次，即使失败或断电也不退，品鉴不扣。status 可查看已用次数。额度绑定当前脚本内容生成的项目 ID 和镜头编号，编辑脚本后会创建新项目。旧任务没有可靠计数时不允许继续抽卡。

连续段的额度按整段评估，且至少 2 次，品鉴不过时才有余量自动重抽一版。设定图和首帧各自最多抽 image_max_draws 次（默认 3），核对不过会重新生成，用尽后停在 draw_limit。


## 中子交付格式

每条正式品鉴面向用户只交付一份三项摘要，依次为分数（百分制）、评论、费用（总 Token 和预估美元金额）。三项属于同一次调用，必须一起呈现。缺失费用时标记未知，不填零。原始证据与计价明细保留在 review.json，摘要写入同目录 review_summary.txt。


## 老登的原文分镜

普通 UTF-8 原稿用 python workflow.py submit 原稿.txt。老登只决定边界，按句末、换行、引号闭合等规则切分，不改写剧情或台词。镜头单中 source_start、source_end 为从零开始的原文字符区间，含起点、不含终点。正文内空格、标点、换行也参与还原校验。带 @ 参数的旧版手工镜头单使用 --annotated。

## 老登交换意见和定稿

临时替代方案：下文的 Opus（初读、提案、定时）和 Fable（复核、定稿）均由 Codex CLI 调用 `gpt-6.3-astra`，推理强度为 high，各步骤使用独立会话。另一位初读者仍为 Gemini 4 Carbon。旧版 Fable 已放行的交接单仍可使用。只有旧版 Opus 初读记录、尚未定稿的章节需要重新初读。

只查看老登准备交给老子的内容，可在对应原文完成初读后运行 `python chapter_exchange.py test.txt --break-before-generation`。该命令复用已有的模型回复，继续必要的复核或返修。复核通过后，交接单写入 `handoff-preview/<原文件哈希>/handoff.json`，该命令不会入队或启动生成。这个断点只影响本次命令，独立运行的章节监听器仍按原配置处理收件箱。

双击 exchange-readers.cmd 默认处理 test.txt。其他章节用 python chapter_exchange.py chapters/chapter-01.txt。先完成对应原文的 reader_probe.py 初读；脚本按 SHA-256 匹配两份成功记录。两位读者并行回应，Opus 提案，Fable 5.2 终审并放行。若退回，Opus 最多返修一次，再由 Fable 5.2 复审。正常四次模型调用，返修时增加两次。每个已验证的回包按提示词保存，恢复时跳过。超时或格式错误的调用可能已计费。分镜以原文行为最小单位，正文由程序切片。
合格镜头单保存为 chapter-plans 下的 handoff.json。对话和复核记录同目录保存。需要进入老子的正式生成队列时用 python workflow.py accept-plan "完整的handoff.json路径"；审片调试本身不启动生成。

## 日常使用

将 UTF-8 文本放入 chapters 目录（支持子目录）。现有登录任务 PianhuangKexing-Review 加载新版后同时监听该目录，复用已验证的初读，再自动交换、提案、复核和交付到生成队列。日常不用运行测试 CMD。chapter-jobs 下每章的 status.json 和 activity.log 可查看进度。相同内容不重复入队；失败退避重试，连续三次失败会暂停。放入新的章节即会产生真实模型调用。旧格式的定稿会自动重新整理成新格式。本次更新不替换 Windows 任务，下次登录自动生效。图片核对在品鉴进程里完成，开始生成前须让该任务加载新版：重新登录，或停止后再启动 PianhuangKexing-Review。

Fable 审核发现问题时，若仅需调整拍法，可直接修改问题镜的 direction 并放行。原文、分镜边界、层次、验收要求保持不变。叙事分歧交回 Opus，最多返修一次。复审仍有叙事分歧则停止交付。editor 记录保留决定、理由和完整新拍法。

在分镜内容确定后，Opus 在 proposal-timing 中补全每镜 seconds，Fable 在 audit-rhythm 中核对动作、对白及全段节奏。时长可返修一次，审核通过才写入最终交接单。accept-plan 拒绝未审核节奏或缺少明确秒数的交接单。

Fable 最终整理设定表，以及逐镜的出镜者、场景、开场画面和画面描述，程序据此合并连续段并拼装提示词；自足校验不过时多一次 Fable 调用。edit-plan.json 为小子保留逐镜剪辑秒数和切点，以及该镜在所属连续段素材里的计划起止秒数。card.json 留供内部任务及审片使用。
