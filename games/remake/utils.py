"""人生重开通用工具(独立实现, 不依赖任何外部项目)。"""

import ast
import logging
import re

logger = logging.getLogger("neko_arcade.remake")


class DummyList(list):
    def __init__(self, lst: list[int]):
        super().__init__(lst)

    def __contains__(self, obj: object) -> bool:
        if isinstance(obj, set):
            for x in self:
                if x in obj:
                    return True
            return False
        return super().__contains__(obj)


def parse_condition(cond: str):
    """把随包条件串编译为白名单 AST 判定器，不再执行任意 Python。"""
    raw = str(cond or "").strip()
    if not raw or len(raw) > 2000:
        logger.warning("条件串为空或过长，按不匹配处理")
        return _invalid_condition(raw)
    translated = _translate_condition(raw)
    try:
        tree = ast.parse(translated, mode="eval")
    except (SyntaxError, ValueError):
        logger.warning("条件语法无效，按不匹配处理: %s", raw[:120])
        return _invalid_condition(raw)
    if not _condition_ast_is_safe(tree):
        logger.warning("条件包含未授权语法，按不匹配处理: %s", raw[:120])
        return _invalid_condition(raw)

    def predicate(prop):
        try:
            return bool(_eval_condition(tree.body, prop))
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            return False

    predicate.__doc__ = raw
    return predicate


_ATTR_RE = re.compile(r"(?<![A-Za-z0-9_])(AEVT|[A-Z]{3})(?![A-Za-z0-9_])")
_NAME_ALLOWED = {"x", "_Membership", "True", "False"}
_COMPARE_OPS = {
    ast.Eq: lambda a, b: a == b,
    ast.NotEq: lambda a, b: a != b,
    ast.Lt: lambda a, b: a < b,
    ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b,
    ast.GtE: lambda a, b: a >= b,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}


def _invalid_condition(raw: str):
    def predicate(_prop):
        return False

    predicate.__doc__ = f"invalid:{raw}"
    return predicate


def _translate_condition(raw: str) -> str:
    def attr(match):
        name = "AVT" if match.group(1) == "AEVT" else match.group(1)
        return f"x.{name}"

    text = _ATTR_RE.sub(attr, raw)
    text = re.sub(r"\?\s*\[", " in _Membership([", text)
    text = re.sub(r"!\s*\[", " not in _Membership([", text)
    text = text.replace("]", "])")
    return text.replace("|", " or ").replace("&", " and ")


def _condition_ast_is_safe(node: ast.AST) -> bool:
    if isinstance(node, ast.Expression):
        return _condition_ast_is_safe(node.body)
    if isinstance(node, ast.BoolOp):
        return isinstance(node.op, (ast.And, ast.Or)) and all(
            _condition_ast_is_safe(v) for v in node.values
        )
    if isinstance(node, ast.Compare):
        return (
            _condition_ast_is_safe(node.left)
            and all(type(op) in _COMPARE_OPS for op in node.ops)
            and all(_condition_ast_is_safe(v) for v in node.comparators)
        )
    if isinstance(node, ast.UnaryOp):
        return isinstance(node.op, (ast.Not, ast.USub, ast.UAdd)) \
            and _condition_ast_is_safe(node.operand)
    if isinstance(node, ast.Attribute):
        return (
            isinstance(node.value, ast.Name)
            and node.value.id == "x"
            and bool(re.fullmatch(r"[A-Z]{3}", node.attr))
        )
    if isinstance(node, ast.Name):
        return node.id in _NAME_ALLOWED
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (bool, int))
    if isinstance(node, ast.List):
        return all(_condition_ast_is_safe(v) for v in node.elts)
    if isinstance(node, ast.Call):
        return (
            isinstance(node.func, ast.Name)
            and node.func.id == "_Membership"
            and len(node.args) == 1
            and not node.keywords
            and isinstance(node.args[0], ast.List)
            and _condition_ast_is_safe(node.args[0])
        )
    return False


def _eval_condition(node: ast.AST, prop):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id == "x":
            return prop
        if node.id == "True":
            return True
        if node.id == "False":
            return False
        if node.id == "_Membership":
            return _Membership
    if isinstance(node, ast.Attribute):
        return getattr(_eval_condition(node.value, prop), node.attr)
    if isinstance(node, ast.List):
        return [_eval_condition(v, prop) for v in node.elts]
    if isinstance(node, ast.Call):
        return _Membership(_eval_condition(node.args[0], prop))
    if isinstance(node, ast.UnaryOp):
        value = _eval_condition(node.operand, prop)
        if isinstance(node.op, ast.Not):
            return not value
        if isinstance(node.op, ast.USub):
            return -value
        return +value
    if isinstance(node, ast.BoolOp):
        values = (_eval_condition(v, prop) for v in node.values)
        return all(values) if isinstance(node.op, ast.And) else any(values)
    if isinstance(node, ast.Compare):
        left = _eval_condition(node.left, prop)
        for op, comparator in zip(node.ops, node.comparators):
            right = _eval_condition(comparator, prop)
            if not _COMPARE_OPS[type(op)](left, right):
                return False
            left = right
        return True
    raise ValueError(f"unsupported condition node: {type(node).__name__}")


def _Membership(values):
    return DummyList(values)
