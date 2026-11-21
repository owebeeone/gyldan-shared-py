// Included by core_provider.h before core_call. Wire conversion for graph
// selections (gyldan/core/graph.h); the encoding is written by
// gyldan_shared._graph and is private to this package.
namespace g = gyldan::core::graph;

std::vector<PyObject *> graph_items(PyObject *object, const char *what) {
    if (!PyTuple_Check(object) && !PyList_Check(object)) {
        throw std::invalid_argument(what);
    }
    std::vector<PyObject *> items;
    const auto size = PySequence_Size(object);
    for (Py_ssize_t index = 0; index < size; ++index) {
        items.push_back(PyTuple_Check(object) ? PyTuple_GetItem(object, index)
                                              : PyList_GetItem(object, index));
    }
    return items;
}

std::optional<std::size_t> graph_count(PyObject *object) {
    if (object == Py_None) {
        return std::nullopt;
    }
    const auto count = PyLong_AsSize_t(object);
    if (PyErr_Occurred()) {
        throw PythonFailure{};
    }
    return count;
}

g::PredicatePtr graph_predicate(PyObject *object);

g::Path graph_path(PyObject *object) {
    g::Path steps;
    for (auto *row : graph_items(object, "graph path must be a sequence")) {
        g::Step step;
        step.property = model_text(core_item(row, 0));
        const auto direction = model_text(core_item(row, 1));
        if (direction == "in") {
            step.direction = g::Direction::in;
            step.concept_name = model_text(core_item(row, 2));
        } else if (direction != "out") {
            throw std::invalid_argument("graph step direction");
        }
        if (core_item(row, 3) != Py_None) {
            step.where = graph_predicate(core_item(row, 3));
        }
        steps.push_back(std::move(step));
    }
    return steps;
}

g::PredicatePtr graph_predicate(PyObject *object) {
    auto predicate = std::make_shared<g::Predicate>();
    const auto kind = model_text(core_item(object, 0));
    if (kind == "condition") {
        predicate->kind = g::PredicateKind::condition;
        predicate->condition = core_condition(core_item(object, 1));
    } else if (kind == "exists") {
        predicate->kind = g::PredicateKind::exists;
        predicate->left = graph_path(core_item(object, 1));
        predicate->negate = core_item(object, 2) == Py_True;
    } else if (kind == "compare") {
        predicate->kind = g::PredicateKind::compare;
        predicate->left = graph_path(core_item(object, 1));
        predicate->right = graph_path(core_item(object, 2));
        predicate->equal = core_item(object, 3) == Py_True;
    } else {
        throw std::invalid_argument("graph predicate kind");
    }
    return predicate;
}

g::NodePtr graph_node(PyObject *object) {
    auto node = std::make_shared<g::Node>();
    const auto kind = model_text(core_item(object, 0));
    if (kind == "ids") {
        node->kind = g::NodeKind::ids;
        for (auto *row : graph_items(core_item(object, 1), "graph ids must be a sequence")) {
            g::Item item;
            if (model_text(core_item(row, 0)) == "param") {
                item.parameter = model_text(core_item(row, 1));
            } else {
                item.identity = c::Uuid::parse(model_text(core_item(row, 1)));
            }
            node->items.push_back(std::move(item));
        }
    } else if (kind == "scan") {
        node->kind = g::NodeKind::scan;
        node->concept_name = model_text(core_item(object, 1));
        if (core_item(object, 2) != Py_None) {
            node->condition = core_condition(core_item(object, 2));
        }
    } else if (kind == "follow") {
        node->kind = g::NodeKind::follow;
        node->source = graph_node(core_item(object, 1));
        node->steps = graph_path(core_item(object, 2));
        node->min_repeat = graph_count(core_item(object, 3)).value_or(0);
        node->max_repeat = graph_count(core_item(object, 4));
        node->include_source = core_item(object, 5) == Py_True;
        node->fanout = graph_count(core_item(object, 6));
    } else if (kind == "union" || kind == "intersect" || kind == "except") {
        node->kind = kind == "union"       ? g::NodeKind::set_union
                     : kind == "intersect" ? g::NodeKind::set_intersect
                                           : g::NodeKind::set_except;
        for (auto *part : graph_items(core_item(object, 1), "graph parts must be a sequence")) {
            node->parts.push_back(graph_node(part));
        }
    } else if (kind == "where") {
        node->kind = g::NodeKind::where;
        node->source = graph_node(core_item(object, 1));
        node->predicate = graph_predicate(core_item(object, 2));
    } else {
        throw std::invalid_argument("graph node kind");
    }
    return node;
}

g::Selection graph_selection(PyObject *object) {
    g::Selection selection;
    for (auto *row : graph_items(core_item(object, 0), "graph rules must be a sequence")) {
        const auto level = graph_count(core_item(row, 2)).value_or(0);
        if (level > static_cast<std::size_t>(g::Detail::full)) {
            throw std::invalid_argument("graph detail level");
        }
        selection.rules.push_back({model_text(core_item(row, 0)), graph_node(core_item(row, 1)),
                                   static_cast<g::Detail>(level)});
    }
    for (auto *row : graph_items(core_item(object, 1), "graph summaries must be a sequence")) {
        auto &fields = selection.summaries[model_text(core_item(row, 0))];
        for (auto *name : graph_items(core_item(row, 1), "summary fields must be a sequence")) {
            fields.push_back(model_text(name));
        }
    }
    return selection;
}

g::Parameters graph_parameters(PyObject *object) {
    g::Parameters parameters;
    for (auto *row : graph_items(object, "graph parameters must be a sequence")) {
        auto &ids = parameters[model_text(core_item(row, 0))];
        for (auto *id : graph_items(core_item(row, 1), "parameter values must be a sequence")) {
            ids.push_back(c::Uuid::parse(model_text(id)));
        }
    }
    return parameters;
}

PyObject *graph_slot(const std::pair<c::Uuid, std::string> &slot) {
    PyOwner name(model_text(slot.second));
    if (!name.get()) {
        throw PythonFailure{};
    }
    return Py_BuildValue("(sO)", slot.first.text().c_str(), name.get());
}

PyObject *graph_id(const c::Uuid &id) {
    return model_text(id.text());
}

// (version, [(id, concept, detail, [(name, value)])], (reads, whole, inward, scans))
PyObject *graph_result(const g::Result &result) {
    PyOwner version(core_version(result.version));
    PyOwner records(PyList_New(0));
    if (!version.get() || !records.get()) {
        throw PythonFailure{};
    }
    for (const auto &[identity, record] : result.records) {
        PyOwner values(core_list(record.values, [](const auto &field) {
            PyOwner name(model_text(field.first));
            PyOwner value(core_value(field.second));
            if (!name.get() || !value.get()) {
                throw PythonFailure{};
            }
            return Py_BuildValue("(OO)", name.get(), value.get());
        }));
        PyOwner row(Py_BuildValue("(ssiO)", identity.text().c_str(),
                                  record.concept_id.text().c_str(), static_cast<int>(record.detail),
                                  values.get()));
        if (!row.get() || PyList_Append(records.get(), row.get()) < 0) {
            throw PythonFailure{};
        }
    }
    const auto &found = result.dependencies;
    PyOwner reads(core_list(found.reads, graph_slot));
    PyOwner whole(core_list(found.whole, graph_id));
    PyOwner inward(core_list(found.inward, graph_slot));
    PyOwner scans(core_list(found.scans, graph_id));
    if (!reads.get() || !whole.get() || !inward.get() || !scans.get()) {
        throw PythonFailure{};
    }
    return Py_BuildValue("(OO(OOOO))", version.get(), records.get(), reads.get(), whole.get(),
                         inward.get(), scans.get());
}
