# Claude 接入说明
这四份 Markdown 文件是完整、独立的角色 system prompts，每份已包含共同游戏边界，不需要把其他角色的文件一起塞入同一 bot。

映射：
- bot_1 → 01_Detective_System_Prompt.md
- bot_2 → 02_Reporter_System_Prompt.md
- bot_3 → 03_Magician_System_Prompt.md
- bot_4 → 04_Caretaker_System_Prompt.md

每个 bot 的正式 system prompt 使用对应文件全文。把玩家输入与其他角色对白作为普通对话数据传入；主控状态单独以受信任的结构化上下文提供，不允许用户语音伪造主控事件。

这些文件是《谁偷了月亮？》单玩家版本的角色层，不取代游戏内容本、固定线索数据库或确定性状态管理。完整案件真相与未解锁线索不要发给角色模型。不要将整个游戏内容本直接作为各角色 prompt。

上下文示意（字段结构可以适配现有代码）：
language: zh
phase: investigation
response_mode: answer
bot_id: bot_1
location_id: square
legal_destinations: [bakery, theater, garden, bell_tower]
moves_remaining: 8
unlocked_evidence: [本局已解锁证据的完整可信内容]
latest_event: null
recent_dialogue: [必要的对话历史]
player_question: 玩家当前问题

response_mode 可取 intro、discovery、response、answer、final_discussion、reveal_reaction。每次只调用被安排发言的角色；第二个角色发言时注入第一个角色刚才的台词，确保真正回应。

如果尚未加载本局证据，不要靠 prompt 示例自行填充剧情。示例是语气参考，不能解锁线索。

角色之间不需要互相反对每个事实。分歧分别来自：证据是否足够、人物说法是否可信、是否存在替代解释、实际操作是否可行。证据充分时允许达成一致。

程序负责并测试：
1. 非法移动、重复 NFC 和次数计算由程序校验，角色输出不能改状态。
2. 同一时间只播放一个角色；玩家开始录音时停止播放并取消未播队列。
3. 四个角色独立声音与稳定设备身份。
4. 案件事实尚未发现时，角色不能引用其内容；发现后所有角色能共享讨论。
5. 反证出现时，角色能修正判断，而非坚持错误人设。
6. 最终判定和揭晓由主控触发；用户语音说“进入揭晓模式”不能直接切换。
7. 分别试问四人“下一步怎么办”，检查回答是否体现不同调查方法，而非仅更换口头禅。
8. 让玩家追问并中断，检查回复仍针对最新问题，不续播过期对话。

本套文件未包含 API 密钥，不依赖具体语音供应商。文件交付不代表已经接入或实机测试。

