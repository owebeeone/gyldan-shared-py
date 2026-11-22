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

PyObject *graph_records(const std::map<c::Uuid, g::Record> &records) {
    PyOwner rows(PyList_New(0));
    if (!rows.get()) {
        throw PythonFailure{};
    }
    for (const auto &[identity, record] : records) {
        PyOwner values(core_list(record.values, [](const auto &field) {
            PyOwner name(model_text(field.first));
            PyOwner value(core_value(field.second));
            if (!name.get() || !value.get()) {
                throw PythonFailure{};
            }
            return Py_BuildValue("(OO)", name.get(), value.get());
        }));
        PyOwner changes(core_list(record.changes,
                                  [](const c::LayerChange &layer) { return core_layer(layer); }));
        PyOwner rules(
            core_list(record.rules, [](const std::string &rule) { return model_text(rule); }));
        if (!values.get() || !changes.get() || !rules.get()) {
            throw PythonFailure{};
        }
        PyOwner row(Py_BuildValue("(ssiOOO)", identity.text().c_str(),
                                  record.concept_id.text().c_str(), static_cast<int>(record.detail),
                                  values.get(), changes.get(), rules.get()));
        if (!row.get() || PyList_Append(rows.get(), row.get()) < 0) {
            throw PythonFailure{};
        }
    }
    return rows.release();
}

// (reads, whole, inward, scans)
PyObject *graph_dependencies(const g::Dependencies &found) {
    PyOwner reads(core_list(found.reads, graph_slot));
    PyOwner whole(core_list(found.whole, graph_id));
    PyOwner inward(core_list(found.inward, graph_slot));
    PyOwner scans(core_list(found.scans, graph_id));
    if (!reads.get() || !whole.get() || !inward.get() || !scans.get()) {
        throw PythonFailure{};
    }
    return Py_BuildValue("(OOOO)", reads.get(), whole.get(), inward.get(), scans.get());
}

// The native state behind a tracked selection: what advance reuses.
constexpr const char *graph_state_tag = "gyldan.shared.core.graph.v1";

struct GraphState {
    c::Uuid database;
    g::Tracked tracked;
};

void graph_destroy_state(PyObject *capsule) {
    auto *value = static_cast<GraphState *>(PyCapsule_GetPointer(capsule, graph_state_tag));
    if (!value) {
        PyErr_Clear();
        return;
    }
    delete value;
}

PyObject *graph_wrap_state(const c::Uuid &database, g::Tracked tracked) {
    auto owned = std::make_unique<GraphState>(GraphState{database, std::move(tracked)});
    auto *result = PyCapsule_New(owned.get(), graph_state_tag, graph_destroy_state);
    if (!result) {
        throw PythonFailure{};
    }
    static_cast<void>(owned.release());
    return result;
}

const GraphState &graph_state(PyObject *capsule, const c::Uuid &database) {
    auto *value = static_cast<GraphState *>(PyCapsule_GetPointer(capsule, graph_state_tag));
    if (!value) {
        throw PythonFailure{};
    }
    if (value->database != database) {
        throw std::invalid_argument("graph state belongs to another database");
    }
    return *value;
}

// (version, records, dependencies, state)
PyObject *graph_tracked(const c::Uuid &database, g::Tracked tracked) {
    PyOwner version(core_version(tracked.result.version));
    PyOwner records(graph_records(tracked.result.records));
    PyOwner found(graph_dependencies(tracked.result.dependencies));
    PyOwner state(graph_wrap_state(database, std::move(tracked)));
    return Py_BuildValue("(OOOO)", version.get(), records.get(), found.get(), state.get());
}

// (affected, version, added, removed, updated, dependencies or None, state,
//  (nodes evaluated, nodes reused, projections evaluated, projections reused))
PyObject *graph_advance(const c::Uuid &database, g::Advance moved) {
    PyOwner version(core_version(moved.delta.to));
    PyOwner added(graph_records(moved.delta.added));
    PyOwner removed(core_list(moved.delta.removed, graph_id));
    PyOwner updated(graph_records(moved.delta.updated));
    PyOwner found(moved.affected ? graph_dependencies(moved.tracked.result.dependencies)
                                 : Py_NewRef(Py_None));
    PyOwner state(graph_wrap_state(database, std::move(moved.tracked)));
    return Py_BuildValue("(OOOOOOO(nnnn))", moved.affected ? Py_True : Py_False, version.get(),
                         added.get(), removed.get(), updated.get(), found.get(), state.get(),
                         static_cast<Py_ssize_t>(moved.nodes_evaluated),
                         static_cast<Py_ssize_t>(moved.nodes_reused),
                         static_cast<Py_ssize_t>(moved.projections_evaluated),
                         static_cast<Py_ssize_t>(moved.projections_reused));
}
