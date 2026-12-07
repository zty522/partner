"""消息清洗与格式化：过滤内部信息，只保留用户可读内容。"""
from __future__ import annotations

import re
from typing import Any


def sanitize_message(text: str) -> str:
    """过滤掉内部路径、bytes、Event 名称、步骤计数等内部信息。"""
    if not text:
        return text
    
    result = text
    
    # 过滤绝对路径
    result = re.sub(r'/mnt/[a-z]/[^\s,，。！？；：\u201c\u201d\u2018\u2019（）\[\]【】]+', '[路径已隐藏]', result)
    result = re.sub(r'[A-Z]:\\[^\s,，。！？；：\u201c\u201d\u2018\u2019（）\[\]【】]+', '[路径已隐藏]', result)
    
    # 过滤 bytes 数（含 [bytes=N] 与 "bytes: N" 两种形态）
    result = re.sub(r'\[bytes?\s*[:=]?\s*\d{1,3}(?:,\d{3})*\]', '[数据量已隐藏]', result, flags=re.IGNORECASE)
    result = re.sub(r'\b(?:bytes?|字节)\s*[:=]?\s*\d{1,3}(?:,\d{3})*\b', '[数据量已隐藏]', result, flags=re.IGNORECASE)
    result = re.sub(r'\b\d{1,3}(?:,\d{3})*\s*(?:bytes?|字节)\b', '[数据量已隐藏]', result, flags=re.IGNORECASE)

    # 业务产物 / 执行动作 整块折叠为一句用户可读说明
    result = re.sub(r'【业务产物】[^\n；;]*', '【产出】已生成数据文件', result)
    result = re.sub(r'【执行动作】[^\n；;]*', '【执行】已执行本轮研究动作', result)

    # 内部术语替换为通俗词（保留句意，面向用户）
    term_map = {
        'handoff': '交接记录', 'baseline': '基线结果', 'candidate': '改进方案',
        'benchmark': '基准测试', '结算': '阶段总结',
        '准入路径': '允许范围', '准入': '输入审核',
        '消费审计': '数据审核', 'dry-run': '预演', '回归测试': '兼容性测试',
        'Shadow': '灰度', '验证层': '验证', '实时性约束': '时效性要求',
        '转移映射': '学习成果映射',
        'admitted inputs': '允许输入清单', 'eligible_count': '合格数量',
        'pytest': '测试', 'budget exhausted': '预算用尽',
        'model-turn budget': '模型执行预算', 'research_succeeded': '研究目标达成',
        'nd(file)': '文件追加逻辑', 'input consumption': '输入消费',
        'eligible_inputs': '允许输入', 'test_metrics': '测试指标',
        '业务轮快照': '运行状态记录', '证据边界': '证据说明', 'evidence': '证据',
    }
    for term, repl in term_map.items():
        result = result.replace(term, repl)
    # 中文语境（如"当前Event业务轮快照"）下 \b 边界不生效：Python re 默认
    # Unicode 模式把中文算作 \w，\bEvent\b 无法匹配中文旁的 Event。改用
    # ASCII 字母数字边界，保证中文相邻的 Event/Flow 也被替换。
    result = re.sub(r'(?<![A-Za-z0-9])Event(?![A-Za-z0-9])', '步骤', result)
    result = re.sub(r'(?<![A-Za-z0-9])Flow(?![A-Za-z0-9])', '流程', result)

    # 大小写不敏感的内部术语映射（优先于通用词，避免半译残留）
    ci_map = {
        r'\binput_eligible\b': '输入资格', r'\binput_eligibility\b': '输入审核',
        r'\bverification_layers\b': '验证结果', r'\btransfer_mapping\b': '学习成果映射',
        r'\bNameError\b': '代码错误', r'\bautonomous_evolution\b': '自进化',
        r'\bsettlement\b': '阶段总结', r'\bfrozen\b': '已冻结',
        r'\bconsumed\b': '已消费', r'\bimproved\b': '有改善',
        r'\bproject_research_cycle\b': '研究流程', r'\bproject_cycle_round\b': '研究轮次',
        r'\binput_consumption\b': '输入消费', r'\biteration_artifact\b': '迭代产物',
        r'\beligible_count\b': '合格数量', r'\bresearch_succeeded\b': '研究目标达成',
        r'\baction_model\-?turn\b': '模型执行预算', r'\bbudget\s+exhausted\b': '预算用尽',
        r'\bpytest\b': '测试', r'\badmitted\s+inputs\b': '允许输入清单',
        r'\beligible_inputs\b': '允许输入', r'\btest_metrics\b': '测试指标',
        r'\bround_goal\b': '本轮目标', r'\bnext_round_goal\b': '下一轮目标',
        r'\blearning_effect\b': '学习效果', r'\boutcome_verify\b': '结果核验',
        r'\bself_improvement_cycle\b': '系统自进化流程',
        r'\blearning_improvement_cycle\b': '主动学习流程',
        r'\bresearch_improvement_cycle\b': '研究改进流程',
        r'\bmessage_delivery\b': '消息投递',
        # v9（问题31 02 机器词残留）：round_0001 / not_executed / required=false /
        # run_count=0 / no_改进方案 / _gate.json / gate_passed / round_evidence /
        # execution_contract 等 summary 路径术语补齐
        r'\bround_\d+\b': '轮次', r'\bnot_executed\b': '未执行',
        r'\brequired\s*=\s*(?:true|false)\b': '[配置项]',
        r'\brun_count\s*=\s*\d+\b': '运行次数',
        r'\bno_改进方案\b': '无改进方案',
        r'\bgate_passed\s*=\s*(?:true|false)\b': '[门禁检查]',
        r'\bround_evidence\b': '轮次证据',
        r'\bexecution_contract\b': '执行记录',
        r'[A-Za-z_\u4e00-\u9fff]+_gate\.json\b': '门禁记录',
        r'\bexpected\.json\b': '预期记录', r'\breading_audit\b': '阅读审计',
        # 问题28/31 剩余缺口（2026-10-18）：回归/落地 job 阶段消息仍可能出现
        r'\bverify\b': '核验', r'\binconclusive\b': '尚未定论',
        r'准入路径': '允许范围', r'冻结哈希': '内容指纹',
        r'\bconsumption\b': '使用记录', r'\bfreeze\b': '固定', r'\bfrozen\b': '已固定',
        r'\btransfer_mapping\b': '学习成果', r'\badoptable\b': '可借鉴',
        r'\bprogram\s+fragment\b': '代码实现', r'程序片段': '代码实现',
        r'\blearning_handoff\b': '学习成果交接',
        r'\bcontent_read_reply\b': '内容阅读回复',
        r'\bverify_artifact_contract\b': '产物核验',
    }
    for pattern, repl in ci_map.items():
        result = re.sub(pattern, repl, result, flags=re.IGNORECASE)
    result = re.sub(r'\bRound\s*(\d+)\b', r'第 \1 轮', result, flags=re.IGNORECASE)
    result = re.sub(r'\brun_narrative\b', '运行记录', result, flags=re.IGNORECASE)
    result = re.sub(r'\blearning_summary\b', '学习总结', result, flags=re.IGNORECASE)
    result = re.sub(r'\bassessment\.json\b', '评估记录', result, flags=re.IGNORECASE)

    # 内部步骤进度短语折叠
    result = re.sub(r'(?:未)?完成（第\s*\d+\s*/\s*\d+\s*步）[：:][^\n]*', '进度：内部流程步骤已完成。', result)
    
    # 过滤 Event 名称（常见内部 Event）；flow 名已在 ci_map 转成用户流程名，不再折叠
    event_names = [
        'local_read', 'local_compare', 'source_extraction', 'handoff',
        'context_recall', 'state_inspect', 'plan_propose', 'action_execute',
        'outcome_verify', 'outcome_reflect', 'settlement', 'input_resolve',
        'input_eligibility', 'round_design', 'round_blueprint_critic'
    ]
    for event in event_names:
        result = re.sub(rf'\b{event}\b', '[处理步骤]', result)
    
    # 过滤步骤计数
    result = re.sub(r'第\s*\d+\s*/\s*\d+\s*步', '[进度]', result)
    result = re.sub(r'\bstep\s+\d+\s*/\s*\d+\b', '[进度]', result, flags=re.IGNORECASE)
    
    # 反引号代码片段折叠（消息里的代码细节对用户无价值，且常被截断成残缺词如 nd(file)/ed）
    result = re.sub(r'`[^`\n]{1,160}`', '程序片段', result)
    # 重复词修复（如"输入输入审核规则""审核审核""阶段阶段总结"）
    result = re.sub(r'(输入|审核|结果|数据|流程|步骤|阶段){2,}', r'\1', result)

    # 过滤 Job ID、Flow ID
    result = re.sub(r'job_[a-f0-9]{8,}', '[任务]', result)
    result = re.sub(r'flow_[a-f0-9]{8,}', '[流程]', result)
    
    # 过滤内部状态码
    result = re.sub(r'\b(?:completed|failed|dispatched|running)\s*=\s*(?:true|false)\b', '[状态]', result, flags=re.IGNORECASE)
    # _userify 剥离键名后残留的孤立 "=true/=false/=0"（如 gate_passed=true → "=true"）
    result = re.sub(r'\b[=:]\s*(?:true|false|\d+)\b', '[状态]', result, flags=re.IGNORECASE)
    # (2026-11-04 直接接管实测) 孤立等号前是空格/中文时 \b 前缀不成立
    # （"导致 =false" 匹配不到），去掉前缀约束兜底清零
    result = re.sub(r'[=:]\s*(?:true|false|\d+)\b', '[状态]', result, flags=re.IGNORECASE)
    result = re.sub(r'\b(?:true|false)\s*=\s*[^\s,，。；：]+', '[状态]', result, flags=re.IGNORECASE)
    
    # P1-②/③ (2026-11-03) 认人锚点：如果消息开头没有称呼，加自然称呼
    _first_line = result.strip().split(chr(10))[0] if result.strip() else ""
    if not any(_first_line.startswith(x) for x in ("你", "天宇", "嗨", "嘿", "喂", "好")):
        if len(result.strip()) > 20:
            result = "你好，" + result.lstrip()

    # P1-②/③ 口语化替换（机器词 → 人话）
    _casual_map = {
        "任务遇到阻碍": "卡住了",
        "外部资料获取失败": "没搜到资料",
        "本地无缓存": "本地没存",
        "暂未找到": "还没找到",
        "下一步计划": "接下来打算",
        "确保能": "争取",
        "执行状态": "进展",
        "环境缺少": "没装",
        "导致无法": "搞不定",
    }
    for k, v in _casual_map.items():
        result = result.replace(k, v)

    # P1-②/③ 补全（2026-11-04 直接接管实测，16:36 实机消息样本定位的残留）：
    # 内部冻结名 "初始结果_第 N 轮" → 第N轮结果（中文轮次残留）
    result = re.sub(r'初始结果[_\u4e00-\u9fff]*第\s*(\d+)\s*轮', r'第\1轮结果', result)
    # 残缺模板句（governance 骨架句残留）
    result = result.replace('Partner 自进化 。', '系统自进化').replace('Partner 自进化', '系统自进化')
    result = result.replace('主动学习 未执行', '主动学习本轮未触发').replace('未执行；', '未触发；')
    # "输入资格/输入审核"（input_eligible 的直译残留）→ 用户话
    result = result.replace('输入资格', '输入核验').replace('输入审核', '输入核验')
    # 夹空格残句（"核验 层指出"）
    result = re.sub(r'\s+层指出', '层指出', result)

    return result


def format_user_message(
    what_done: str,
    what_got: str,
    next_step: str,
    why: str
) -> str:
    """格式化用户消息，只说四件事。"""
    parts = []
    if what_done:
        parts.append(f"【做了什么】\n{what_done}")
    if what_got:
        parts.append(f"\n【得到什么】\n{what_got}")
    if next_step:
        parts.append(f"\n【下一步】\n{next_step}")
    if why:
        parts.append(f"\n【为什么】\n{why}")
    return '\n'.join(parts)


def format_failure_message(
    what_tried: list[str],
    why_failed: str,
    how_recover: str
) -> str:
    """格式化失败消息，解释三件事。"""
    parts = []
    if what_tried:
        tried_list = '\n'.join(f"  • {item}" for item in what_tried)
        parts.append(f"【尝试了什么】\n{tried_list}")
    if why_failed:
        parts.append(f"\n【为什么失败】\n{why_failed}")
    if how_recover:
        parts.append(f"\n【下一步怎么恢复】\n{how_recover}")
    return '\n'.join(parts)


# Event 定义
from partner.event_fabric.catalog import EventDefinition

def message_sanitize_handler(ctx: Any, params: dict) -> dict:
    """消息清洗 Event 处理器"""
    # 从上游节点（deduplicate）的输出中读取消息文本
    # runner.py 将上游输出放在 params['previous'] 中
    previous = params.get('previous', {})
    text = previous.get('message', '') or params.get('message', '') or params.get('text', '')
    
    cleaned = sanitize_message(text)
    return {
        'ok': True,
        'status': 'completed',
        'cleaned_text': cleaned,
        'original_length': len(text),
        'cleaned_length': len(cleaned)
    }

message_sanitize_event = EventDefinition(
    name='message.sanitizer',
    series='project',
    description='消息清洗：过滤内部路径、bytes、Event 名称等',
    handler=message_sanitize_handler
)
