"""Wire encoding for native graph selections (gyldan_core.graph -> gyldan/core/graph.h).

The tuples written here are read by native/graph_bridge.h. They are private to
this package and may change with it.
"""

from gyldan_core.conditions import Condition
from gyldan_core.errors import NotAcceptable
from gyldan_core.graph import (
    Compare, Direction, Except, Exists, Follow, Ids, Intersect, Param, Scan, Union, Where,
)


def _path(steps, condition):
    return tuple(
        (
            step.property,
            "in" if step.direction is Direction.IN else "out",
            step.concept,
            None if step.where is None else _predicate(step.where, condition),
        )
        for step in steps
    )


def _predicate(predicate, condition):
    if isinstance(predicate, Exists):
        return ("exists", _path(predicate.steps, condition), bool(predicate.negate))
    if isinstance(predicate, Compare):
        return (
            "compare", _path(predicate.left, condition), _path(predicate.right, condition),
            bool(predicate.equal),
        )
    if isinstance(predicate, Condition):
        return ("condition", condition(predicate))
    raise NotAcceptable("invalid_predicate")


def _node(node, condition):
    if isinstance(node, Param):
        return ("ids", (("param", node.name),))
    if isinstance(node, Ids):
        return ("ids", tuple(
            ("param", item.name) if isinstance(item, Param) else ("id", item)
            for item in node.items
        ))
    if isinstance(node, Scan):
        return ("scan", node.concept, None if node.where is None else condition(node.where))
    if isinstance(node, Follow):
        return (
            "follow", _node(node.source, condition), _path(node.steps, condition),
            node.min_repeat, node.max_repeat, bool(node.include_source), node.fanout,
        )
    if isinstance(node, Union):
        return ("union", tuple(_node(part, condition) for part in node.parts))
    if isinstance(node, Intersect):
        return ("intersect", tuple(_node(part, condition) for part in node.parts))
    if isinstance(node, Except):
        return ("except", (_node(node.left, condition), _node(node.right, condition)))
    if isinstance(node, Where):
        return ("where", _node(node.source, condition), _predicate(node.predicate, condition))
    raise NotAcceptable("invalid_set")


def encode_selection(selection, condition):
    rules = tuple(
        (rule.name, _node(rule.set, condition), rule.detail.value) for rule in selection.rules
    )
    summaries = tuple((name, tuple(fields)) for name, fields in selection.summaries.items())
    return (rules, summaries)


def encode_parameters(params):
    rows = []
    for name, value in (params or {}).items():
        rows.append((name, (value,) if isinstance(value, str) else tuple(value)))
    return tuple(rows)
