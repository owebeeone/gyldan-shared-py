#pragma once

#include <gyldan/core/records.h>
#include <gyldan/engine/migration_metadata.h>
#include "journal_v3_wire.h"

namespace journal_upgrade {
using namespace gyldan;
namespace metadata = engine::migration::metadata_detail;
namespace encoding = core::migration_encoding;

struct ChildDefinition {
    core::Uuid parent;
    long long mode;
};

// A capture can refer to a sibling whose journal sorts after its own. Collect
// definitions from committed records before translating any database captures.
class LegacyCatalog {
    core::Uuid root_;
    std::map<core::Uuid, ChildDefinition> children_;
    struct Creation {
        core::Uuid kind;
        core::ChangeNumber change;
    };
    std::map<std::pair<core::Uuid, core::Uuid>, Creation> creations_;

  public:
    explicit LegacyCatalog(core::Uuid root) : root_(root) {}

    bool adopted(core::Uuid handle) const {
        return handle == root_ || children_.contains(handle);
    }

    void observe(core::Uuid owner, const journal_v3::Record &record,
                 std::optional<core::ChangeNumber> change) {
        if (record.child) {
            const auto &child = *record.child;
            const auto id = core::RecordFields::uuid(child.handle);
            if (child.parents.size() != 1 || core::RecordFields::uuid(child.parents[0]) != owner ||
                id == owner || id == root_ || child.mode < 0 || child.mode > 1 ||
                !children_.emplace(id, ChildDefinition{owner, child.mode}).second) {
                throw base::Damaged(base::Damage::inconsistent, "legacy child definition");
            }
        }
        if (record.create && change) {
            const auto &row = *record.create;
            creations_.try_emplace({owner, core::RecordFields::uuid(row.instance)},
                                   Creation{core::RecordFields::uuid(row.concept_id), *change});
        }
    }

    taut::CaptureGraph graph(const std::vector<taut::Layer> &layers) const {
        if (layers.empty() || core::RecordFields::uuid(layers.back().handle) != root_) {
            throw base::Damaged(base::Damage::missing, "legacy capture root");
        }
        taut::CaptureGraph result;
        result.nodes.reserve(layers.size());
        auto parent = root_;
        std::set<core::Uuid> seen;
        for (const auto &layer : layers | std::views::reverse) {
            const auto handle = core::RecordFields::uuid(layer.handle);
            if (!seen.insert(handle).second) {
                throw base::Damaged(base::Damage::inconsistent, "duplicate legacy layer");
            }
            taut::CaptureNode node{layer.handle, layer.change, {}};
            if (!result.nodes.empty()) {
                const auto definition = children_.find(handle);
                if (definition == children_.end() || definition->second.parent != parent) {
                    throw base::Damaged(base::Damage::inconsistent, "legacy capture parent");
                }
                node.links.push_back({definition->second.mode,
                                      static_cast<long long>(result.nodes.size() - 1)});
            }
            result.nodes.push_back(std::move(node));
            parent = handle;
        }
        return result;
    }

    std::optional<core::Uuid> kind(core::Uuid instance, core::Uuid owner, core::ChangeNumber change,
                                   const std::vector<taut::Layer> &base) const {
        const auto local = creations_.find({owner, instance});
        if (local != creations_.end() && local->second.change <= change) {
            return local->second.kind;
        }
        for (const auto &layer : base) {
            const auto found = creations_.find({core::RecordFields::uuid(layer.handle), instance});
            if (found != creations_.end() &&
                found->second.change <= core::RecordFields::change(layer.change)) {
                return found->second.kind;
            }
        }
        return std::nullopt;
    }

    core::Version version(json::Value value, std::string &legacy_json) const {
        core::record_detail::Arena arena;
        std::vector<taut::Layer> layers;
        std::vector<std::string> rows;
        for (const auto entry : value.as_array()) {
            const auto pair = entry.as_array();
            if (pair.size() != json::ElementCount::elements(2)) {
                throw base::Damaged(base::Damage::invalid_value, "legacy migration metadata");
            }
            auto it = pair.begin();
            const auto handle = metadata::uuid((*it).as_string());
            const auto number = metadata::decimal<std::uint64_t>((*++it).as_string());
            layers.push_back({arena.id(handle), arena.counter(core::ChangeNumberCodec::from_external(number))});
            rows.push_back(encoding::detail::array({encoding::quoted(handle.text()),
                                                    encoding::quoted(std::to_string(number))}));
        }
        legacy_json = encoding::detail::array(rows);
        return core::Version(graph(layers));
    }

    std::string upgrade_version(std::string_view text) const {
        const auto doc = json::Document::parse(text, {.max_depth = json::NestingDepth::levels(8)});
        std::string canonical;
        const auto result = version(doc.root(), canonical);
        if (canonical != text) {
            throw base::Damaged(base::Damage::invalid_value, "legacy migration metadata");
        }
        return result.to_text();
    }

    std::string upgrade_evidence(std::string_view text) const {
        const auto doc = json::Document::parse(text, {.max_depth = json::NestingDepth::levels(8)});
        std::vector<std::string> source_rows, target_rows;
        for (const auto entry : doc.root().as_array()) {
            const auto object = entry.as_object();
            std::string old_version;
            const auto capture = version(metadata::member(object, "version"), old_version);
            const auto handle = metadata::uuid(metadata::member(object, "handle").as_string());
            if (handle != capture.layers().front().handle) {
                throw base::Damaged(base::Damage::invalid_value, "legacy migration metadata");
            }
            const auto pack = [&](std::string encoded) {
                const auto field = [&](std::string_view name) {
                    return encoding::quoted(metadata::member(object, name).as_string());
                };
                auto definition = metadata::optional_uuid(metadata::member(object, "definition"));
                return encoding::detail::object({
                    {"definition", definition ? encoding::quoted(definition->text()) : "null"},
                    {"digest", field("digest")}, {"handle", encoding::quoted(handle.text())},
                    {"key", encoding::key(metadata::decode_key(metadata::member(object, "key")))},
                    {"kind", field("kind")}, {"property", field("property")},
                    {"record", field("record")}, {"side", field("side")}, {"step", field("step")},
                    {"version", std::move(encoded)}});
            };
            source_rows.push_back(pack(old_version));
            target_rows.push_back(pack(encoding::quoted(capture.to_text())));
        }
        if (!std::ranges::is_sorted(source_rows) ||
            std::adjacent_find(source_rows.begin(), source_rows.end()) != source_rows.end() ||
            encoding::detail::array(source_rows) != text) {
            throw base::Damaged(base::Damage::invalid_value, "legacy migration metadata");
        }
        std::ranges::sort(target_rows);
        return encoding::detail::array(target_rows);
    }

    // Legacy journals store a slot's property name. Resolve the stable
    // definition by its owning concept before interpreting a string.
    std::optional<std::string> metadata_text(core::Uuid kind, const taut::Set &set) const {
        using namespace engine::migration;
        const auto field = std::ranges::find_if(metadata::vocabulary_fields, [&](const auto &item) {
            return item.owner == kind && item.name == set.property;
        });
        if (field == metadata::vocabulary_fields.end()) {
            return {};
        }
        const bool schema = kind == migration_schema_concept;
        const bool binding = kind == migration_binding_concept;
        const bool receipt = kind == migration_applied_concept;
        if (!(schema || binding || receipt)) {
            return {};
        }
        if (field->name == "format") {
            const auto prefix = schema ? "gyldan.migration_schema.v" :
                                binding ? "gyldan.migration_binding.v" : "gyldan.migration_applied.v";
            if (!set.value.text || *set.value.text != std::string(prefix) + "1") {
                throw base::Damaged(base::Damage::invalid_value, "legacy migration metadata");
            }
            return std::string(prefix) + "2";
        }
        if ((schema && field->name == "view") ||
            ((binding || receipt) && field->name == "source_version")) {
            if (!set.value.text) {
                throw base::Damaged(base::Damage::invalid_value, "legacy migration metadata");
            }
            return upgrade_version(*set.value.text);
        }
        if (receipt && (field->name == "read_set" || field->name == "retained")) {
            if (!set.value.text) {
                throw base::Damaged(base::Damage::invalid_value, "legacy migration metadata");
            }
            return upgrade_evidence(*set.value.text);
        }
        return {};
    }
};
} // namespace journal_upgrade
