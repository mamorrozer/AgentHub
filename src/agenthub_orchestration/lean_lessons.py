"""Small reviewed engineering lessons. Never replay worker output as instructions."""
import re

# Only rules with a local reproducer. Do not carry project names or source to other jobs.
RULES = (
    ("test-output", r"pytest|unittest|ctest|测试摘要|test summary",
     "混排多套测试摘要，交换失败与成功的顺序。外层退出码为零时仍核对失败、跳过、零测试及总数。"),
    ("fragment", r"分片|重组|fragment|reassembl",
     "验证乱序、重复和替换。构造校验和正确但元数据错误的帧，随后补齐原消息，核实内容与丢弃计数。"),
    ("state-transition", r"状态|切换|连续性|transition|retarget|调帧",
     "核验状态保留时改变后续输入，让预期与错误重置的结果可区分。"),
    ("layout", r"张量|轴序|布局|tensor|layout",
     "对称变换输入方向并独立改变维度，比较每个既有样本，防止一个修复抵消另一个回归。"),
    ("meter", r"累计|计数|counter|uint64",
     "单独改变一个计数器，并检验其他计数器不变时的行为。用整数边界检验舍入与溢出。"),
)


def lessons(goal):
    return {key: text for key, pattern, text in RULES if re.search(pattern,goal,re.I)}
