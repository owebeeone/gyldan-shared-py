#include <filesystem>
#include <iostream>
#include <string>
#include <type_traits>
#include <gyldan/core/migration_encoding.h>
#include <gyldan/core/records.h>
#include <gyldan/journal/journal.h>
#include <gyldan/shared/unit_files.h>
#include <gyldan/mapped/segment_files.h>
#include <gyldan/shared/discovery.h>
#include <gyldan/shared/authority.h>
#include <gyldan/shared/database.h>
#include "stream_inspection.h"

namespace s = gyldan::shared;
namespace f = gyldan::files;
namespace c = gyldan::core;

void print_placement(const c::Key &key, const c::PlacementToken &incarnation,
                     const c::MapPlacement &placement) {
    std::cout << c::migration_encoding::key(key) << '\t' << incarnation.origin.text() << '\t'
              << incarnation.rank << '\t' << placement.token.origin.text() << '\t'
              << placement.token.rank << '\t'
              << (placement.recipe ? c::migration_encoding::hex(*placement.recipe) : "absent")
              << '\n';
}

std::u8string decoded(std::string_view hex) {
    std::u8string value;
    if (hex.size() % 2 != 0) {
        throw std::invalid_argument("odd fixture path");
    }
    for (std::size_t i = 0; i < hex.size(); i += 2) {
        value.push_back(
            static_cast<char8_t>(std::stoul(std::string(hex.substr(i, 2)), nullptr, 16)));
    }
    return value;
}

bool is_fixture_directory(const std::filesystem::path &root) {
    return std::filesystem::equivalent(root.parent_path(),
                                       std::filesystem::temp_directory_path()) &&
           root.filename().native().starts_with(f::detail::native_ascii("gyldan-shared-py-"));
}

namespace gyldan::engine::detail {
enum class FixtureTransition { split, combine };

// This separately built fixture authors an exact transition on disposable
// test storage. The Python extension has no unguarded publication route.
struct MigrationFixtureAccess {
    template <class Engine, class Journal>
    static void publish_legacy_map(Engine &engine, Journal journal,
                                   std::shared_ptr<const c::ViewGuard> guard,
                                   c::Uuid target, const std::vector<SlotDelta> &edits) {
        const auto session =
            engine.make_session(f::SystemUuidSource{}, std::move(journal), std::move(guard));
        const auto root = session->database->root;
        if (!root) {
            throw std::invalid_argument("map fixture requires a committed root");
        }
        std::vector<c::Handle> pending{session->root(root->label)};
        while (!pending.empty()) {
            auto selected = std::move(pending.back());
            pending.pop_back();
            if (selected.uuid() != target) {
                const auto children = selected.children();
                pending.insert(pending.end(), children.begin(), children.end());
                continue;
            }
            const auto unit = session->database->units.at(target);
            const auto endpoint = session->endpoint(unit, {});
            session->start(unit, endpoint);
            auto &transaction = *endpoint->transaction->logical;
            for (const auto &edit : edits) {
                if (edit.value) {
                    transaction.set(edit.slot, *edit.value);
                } else {
                    transaction.remove(edit.slot);
                }
            }
            using Session = std::remove_reference_t<decltype(*session)>;
            const typename Session::Handle handle(session, unit);
            // Keep the original map placement frontier while authoring
            // bindings that the newer ordinary structural gate refuses.
            session->commit(unit, endpoint, [&](const auto &logical, auto &frontier) {
                return handle.guard_direct_migration_tail(logical.base_view(), logical.view(), {},
                                                          &frontier, false);
            });
            session->close_session();
            return;
        }
        throw std::invalid_argument("unknown map fixture handle");
    }

    template <class Engine, class Journal>
    static void inspect_placement(Engine &engine, Journal journal,
                                  std::shared_ptr<const c::ViewGuard> guard, const c::Version &version,
                                  c::Uuid instance, std::string_view property) {
        const auto session =
            engine.make_session(f::SystemUuidSource{}, std::move(journal), std::move(guard));
        const auto root = session->database->root;
        if (!root) {
            throw std::invalid_argument("placement fixture requires a committed root");
        }
        const auto selected = version.layers().front().handle;
        auto owner = session->root(root->label);
        std::vector<c::Uuid> owners;
        auto index = version.graph().nodes.size() - 1;
        while (!version.graph().nodes[index].links.empty()) {
            owners.push_back(version.layer(index).handle);
            index = static_cast<std::size_t>(version.graph().nodes[index].links.front().target);
        }
        for (auto at = owners.rbegin(); at != owners.rend(); ++at) {
            const auto children = owner.children();
            const auto child = std::ranges::find(children, *at, &c::Handle::uuid);
            if (child == children.end()) {
                throw std::invalid_argument("placement fixture version child");
            }
            owner = *child;
        }
        const auto unit = session->database->units.at(selected);
        const auto view = session->with_storage_admission([&] {
            return session->database->historical(unit, version);
        });
        for (const auto &key : view.keys(instance, property)) {
            const auto raw = view.resolve_slot(instance, property, key).placement;
            if (!raw) {
                throw std::runtime_error("placement fixture missing raw incarnation");
            }
            print_placement(key, raw->incarnation,
                            view.map_placement({instance, std::string(property), key}));
        }
        session->close_session();
    }

    template <class Engine, class Journal>
    static c::Uuid publish(Engine &engine, Journal journal,
                           std::shared_ptr<const c::ViewGuard> guard, c::Uuid subject,
                           std::string manifest, FixtureTransition transition) {
        const auto session =
            engine.make_session(f::SystemUuidSource{}, std::move(journal), std::move(guard));
        const auto unit = session->database->root;
        if (!unit) {
            throw std::invalid_argument("migration fixture requires a committed root");
        }
        const auto root = session->root(unit->label);
        const auto endpoint = session->endpoint(unit, {});
        const auto view = session->read(unit, *endpoint).committed();
        using View = std::remove_cvref_t<decltype(view)>;

        const auto graph = migration::capture_graph(view, view.visible_concepts());
        const auto *old = migration::descriptor(graph, subject);
        if (!old) {
            throw std::invalid_argument("missing fixture source concept");
        }
        constexpr std::string_view split_source =
            "class SplitDuration:\n"
            "    def migrator(self, old, new):\n"
            "        duration = old.duration_seconds\n"
            "        if duration == -2:\n"
            "            new.whole_minutes = 1\n"
            "            return\n"
            "        if duration == -3:\n"
            "            new.whole_minutes = -1\n"
            "            return\n"
            "        if duration < 0:\n"
            "            raise ValueError('duration must be nonnegative')\n"
            "        new.whole_minutes, new.remaining_seconds = divmod(duration, 60)\n";
        constexpr std::string_view combine_source =
            "class CombineDuration:\n"
            "    def migrator(self, old, new):\n"
            "        new.total_seconds = 60 * old.whole_minutes + old.remaining_seconds\n";
        const bool split = transition == FixtureTransition::split;
        const auto previous = migration::migration_head(view, subject);
        if (split ? previous.has_value() || !migration::binding(old, "duration_seconds")
                  : !previous || !migration::binding(old, "whole_minutes") ||
                        !migration::binding(old, "remaining_seconds")) {
            throw std::invalid_argument("missing fixture source schema");
        }
        auto target = *old;
        std::erase_if(target.properties, [split](const auto &property) {
            return split ? property.name == "duration_seconds"
                         : property.name == "whole_minutes" || property.name == "remaining_seconds";
        });
        if (split) {
            c::PropertyDefinition minutes{
                session->next(), "whole_minutes", c::PropertyType::number,
                c::Required::required, {}, {}};
            minutes.validator =
                R"({"op":"ge","left":{"kind":"$self"},"right":{"kind":"literal","type":"integer","data":"0"}})";
            target.properties.push_back(std::move(minutes));
        }
        target.properties.push_back({session->next(), split ? "remaining_seconds" : "total_seconds",
                                     c::PropertyType::number, c::Required::required, {}, {}});
        std::vector<c::Uuid> depends_on;
        if (previous) {
            depends_on.push_back(*previous);
        }
        const auto source = split ? split_source : combine_source;
        const auto prepared = root.prepare_schema_change({
            subject, split ? "fixture_split_duration" : "fixture_combine_duration", {target},
            c::PythonMigrationScript{std::string(source), split ? "SplitDuration" : "CombineDuration",
                                     std::move(manifest),
                                     c::migration_encoding::digest(source)},
            depends_on, {}, {}, c::ValidatorRetention::retain_existing});
        const auto &capture =
            dynamic_cast<const migration::Prepared<View> &>(*prepared.state());
        const auto pin = std::ranges::find_if(capture.views, [&](const auto &item) {
            return item.topology.handle == unit->id;
        });
        if (pin == capture.views.end() || !pin->source || !pin->target || !pin->issues.empty()) {
            throw std::invalid_argument("incomplete fixture schema");
        }
        const auto next_change = pin->source->anchor.layers().front().change.next();
        const auto target_at_publication = [&](const auto &selected) {
            auto target_schema = *selected.target;
            if (selected.affected) {
                target_schema.anchor = migration::publication_detail::publication_anchor(
                    selected.source->anchor, unit->id, next_change);
            }
            return target_schema;
        };
        std::vector<migration::StoredBinding> bindings;
        for (const auto &selected : capture.views) {
            if (!selected.source || !selected.target || !selected.issues.empty()) {
                throw std::invalid_argument("incomplete fixture binding");
            }
            const auto role = selected.topology.handle == unit->id
                                  ? migration::BindingRole::publisher
                                  : selected.affected ? migration::BindingRole::overlay
                                                      : migration::BindingRole::cow_retained;
            bindings.push_back({
                session->next(), selected.topology.handle, *selected.source,
                target_at_publication(selected), selected.source->anchor, role,
                selected.topology.closed, capture.topology_digest(),
                c::migration_encoding::digest("fixture scan")});
        }
        const migration::StoredTransition step{
            capture.migration, subject, capture.proposal().name, *pin->source,
            target_at_publication(*pin),
            capture.proposal().script, capture.proposal().depends_on, {}, {},
            capture.proposal().validator_policy,
            std::move(bindings), c::migration_encoding::digest("fixture assessment")};
        auto batch = migration::transition_batch(view, step);
        for (const auto definition : capture.effects.definitions) {
            batch.instances.push_back({definition, c::builtins::property_id});
        }
        for (const auto &[slot, value] : capture.effects.slots) {
            const auto &[record, property, key] = slot;
            batch.slots.push_back({{record, property, key}, value});
        }
        session->start(unit, endpoint);
        auto &transaction = *endpoint->transaction->logical;
        using Txn = std::remove_reference_t<decltype(transaction)>;
        transaction.attach_migration_batch(batch.instances, batch.slots, batch.stores,
                                           Txn::MigrationBatchKind::logical);
        session->commit(unit, endpoint, [](const Txn &, auto &) {
            return std::shared_ptr<const void>{};
        });
        session->close_session();
        return step.id;
    }
};
} // namespace gyldan::engine::detail

template <class Publish>
decltype(auto) publish_fixture(const std::filesystem::path &path, c::Uuid database_id,
                               Publish &&publish) {
    auto folder = f::DiskFolders{}.open(f::FolderPath::from_native(path));
    const auto database = s::DatabaseId::from_uuid(database_id);
    const auto selected =
        s::Discovery(folder).select(s::DatabaseSelector::by_id(database), s::Access::read_write);
    auto native = s::Database<>::Controller::open({
        .folder = folder,
        .database = database,
        .stem = selected.naming_stem(),
        .root = selected.root_journal().header.unit,
        .process = std::make_shared<const f::SystemProcess>(),
        .boot = f::SystemBoot{},
        .uuids = s::Database<>::Controller::Uuids(f::SystemUuidSource{}),
    });
    auto journal = s::JournalRouter(
        [factory = native.factory](c::Uuid unit) { return factory.journal_binding(unit); },
        s::SessionJournalSink{native.factory.control()});
    return std::forward<Publish>(publish)(native.engine, std::move(journal),
                                          native.factory.control()->guard(s::ViewUse::retained));
}

void inspect_activation_recipes(const std::filesystem::path &path, c::Uuid database_id,
                                c::Uuid instance, std::string_view property,
                                std::optional<c::Uuid> scoped_source = std::nullopt) {
    auto folder = f::DiskFolders{}.open(f::FolderPath::from_native(path));
    const auto database = s::DatabaseId::from_uuid(database_id);
    const auto selected =
        s::Discovery(folder).select(s::DatabaseSelector::by_id(database), s::Access::read_only);
    const auto journal_name = scoped_source
        ? selected.journal_chain(s::UnitId::from_uuid(*scoped_source)).front().journal.name
        : selected.root_journal().name;
    auto file = folder.open(journal_name, {f::FileAccess::read_only});
    namespace j = gyldan::journal;
    auto reader = j::JournalReader<f::DiskFile>::open(std::move(file));
    const auto ended = reader.for_each_committed([&](const j::CommittedTransaction &entry) {
        if (entry.records.empty()) {
            return; // Main lifecycle controls carry no model commit.
        }
        const auto commit = c::decode_commit(entry.commit_body);
        for (const auto &encoded : commit.wire().map_activations) {
            const auto activation = c::RecordFields::activation(encoded);
            if (activation.instance != instance || activation.property != property) {
                continue;
            }
            for (const auto &row : activation.entries) {
                if (scoped_source) {
                    std::cout << activation.owner.handle.text() << '\t'
                              << c::ChangeNumberCodec::to_external(activation.owner.change) << '\t'
                              << activation.scope.text() << '\t' << activation.binding.definition.text() << '\t'
                              << c::migration_encoding::version(activation.before) << '\t';
                }
                print_placement(row.key, row.incarnation, row.placement);
            }
        }
    });
    if (ended.end != j::JournalEnd::clean) {
        throw std::runtime_error("fixture journal did not end cleanly");
    }
}

void inspect_map_placement(const std::filesystem::path &path, c::Uuid database_id,
                           c::Uuid instance, std::string_view property, const c::Version &version) {
    auto folder = f::DiskFolders{}.open(f::FolderPath::from_native(path));
    const auto database = s::DatabaseId::from_uuid(database_id);
    const auto selected =
        s::Discovery(folder).select(s::DatabaseSelector::by_id(database), s::Access::read_only);
    auto native = s::Database<>::Controller::open({
        .folder = folder,
        .database = database,
        .stem = selected.naming_stem(),
        .root = selected.root_journal().header.unit,
        .process = std::make_shared<const f::SystemProcess>(),
        .boot = f::SystemBoot{},
        .uuids = s::Database<>::Controller::Uuids(f::SystemUuidSource{}),
        .access = s::Access::read_only,
    });
    auto journal = s::JournalRouter(
        [factory = native.factory](c::Uuid unit) { return factory.journal_binding(unit); },
        s::SessionJournalSink{native.factory.control()});
    gyldan::engine::detail::MigrationFixtureAccess::inspect_placement(
        native.engine, std::move(journal), native.factory.control()->guard(s::ViewUse::retained),
        version, instance, property);
}

int main(int argc, char **argv) {
    try {
        if (argc < 3) {
            return 2;
        }
        const auto root = std::filesystem::path(decoded(argv[2]));
        const auto path = root / ".gyldan";
        f::DiskFolders folders;
        if (std::string_view(argv[1]) == "clean") {
            if (!is_fixture_directory(root)) {
                return 3;
            }
            auto folder = folders.open(f::FolderPath::from_native(path));
            for (const auto &name : folder.entries()) {
                if (name.native() != "logs") {
                    folder.remove(name);
                }
            }
            return 0;
        }
        const std::string_view command(argv[1]);
        if (command == "oversized-v5") {
            if (argc != 4 || !is_fixture_directory(root)) {
                return 4;
            }
            auto folder = folders.open(f::FolderPath::from_native(path));
            stream_inspection::oversized(folder, c::Uuid::parse(argv[3]));
            return 0;
        }
        if (command == "inspect-v5" || command == "inspect-v6") {
            if (argc != 3 || !is_fixture_directory(root)) {
                return 4;
            }
            auto folder = folders.open(f::FolderPath::from_native(path));
            stream_inspection::inspect(folder, command == "inspect-v6");
            return 0;
        }
        if (command == "activation-recipes") {
            if (argc != 6 || !is_fixture_directory(root)) {
                return 4;
            }
            inspect_activation_recipes(
                path, c::Uuid::parse(argv[3]), c::Uuid::parse(argv[4]), argv[5]);
            return 0;
        }
        if (command == "scoped-activation-rows") {
            if (argc != 7 || !is_fixture_directory(root)) {
                return 4;
            }
            inspect_activation_recipes(path, c::Uuid::parse(argv[3]), c::Uuid::parse(argv[4]),
                                       argv[5], c::Uuid::parse(argv[6]));
            return 0;
        }
        if (command == "effective-map-positions") {
            if (argc != 7 || !is_fixture_directory(root)) {
                return 4;
            }
            inspect_map_placement(path, c::Uuid::parse(argv[3]), c::Uuid::parse(argv[4]), argv[5],
                                  c::Version::from_text(argv[6]));
            return 0;
        }
        if (command == "publish-split" || command == "publish-combine") {
            if (argc != 6 || !is_fixture_directory(root)) {
                return 4;
            }
            const auto manifest = decoded(argv[5]);
            using gyldan::engine::detail::FixtureTransition;
            const auto migration = publish_fixture(path, c::Uuid::parse(argv[3]),
                [&](auto &engine, auto journal, auto guard) {
                    return gyldan::engine::detail::MigrationFixtureAccess::publish(
                        engine, std::move(journal), std::move(guard), c::Uuid::parse(argv[4]),
                        std::string(reinterpret_cast<const char *>(manifest.data()), manifest.size()),
                        command == "publish-split" ? FixtureTransition::split : FixtureTransition::combine);
                });
            std::cout << migration.text() << '\n';
            return 0;
        }
        if (command == "publish-legacy-map") {
            if (argc < 9 || (argc - 5) % 4 != 0 || !is_fixture_directory(root)) {
                return 4;
            }
            std::vector<gyldan::engine::SlotDelta> edits;
            for (auto index = 5; index < argc; index += 4) {
                const std::string_view operation(argv[index]);
                const auto record = c::Uuid::parse(argv[index + 1]);
                const std::string payload(argv[index + 3]);
                if (operation == "shape" && (payload == "list" || payload == "map")) {
                    edits.push_back({{record, "shape", c::Key::none()}, c::Value::string(payload)});
                } else if (operation == "bind") {
                    edits.push_back({{record, "properties", c::Key::text(argv[index + 2])},
                                     c::Value::reference(c::Uuid::parse(payload))});
                } else if (operation == "number") {
                    const auto key = c::Key::integer(c::BigInt::from_int64(std::stoll(argv[index + 2])));
                    const auto value = payload == "absent"
                        ? std::nullopt
                        : std::optional(c::Value::bigint(c::BigInt::from_int64(std::stoll(payload))));
                    edits.push_back({{record, "numbers", key}, value});
                } else {
                    return 4;
                }
            }
            publish_fixture(path, c::Uuid::parse(argv[3]), [&](auto &engine, auto journal, auto guard) {
                gyldan::engine::detail::MigrationFixtureAccess::publish_legacy_map(
                    engine, std::move(journal), std::move(guard), c::Uuid::parse(argv[4]), edits);
            });
            return 0;
        }
        if (argc != 4 || std::string_view(argv[1]) != "seed") {
            return 4;
        }
        // Existing-directory scaffolding, then only public UnitFiles APIs.
        // This does not pretend Windows supports durable recursive mkdir.
        std::filesystem::create_directories(path);
        auto folder = folders.open(f::FolderPath::from_native(path));
        auto uuids = f::SystemUuidSource{};
        const auto database = s::DatabaseId::from_uuid(uuids.next());
        const auto unit = s::UnitId::from_uuid(database.uuid());
        auto process = f::SystemProcess{};
        auto boot = f::SystemBoot{};
        auto watch = s::NoWatch{};
        s::Authority authority(folder, process);
        auto lease = authority.unit(database, unit);
        s::UnitFiles<gyldan::mapped::SegmentFiles<>, f::DiskFolder, f::SystemBoot,
                     f::SystemUuidSource, s::NoWatch>
            files(folder, boot, uuids, watch);
        files.create({s::DatabaseStem::from_text(argv[3]), {database, unit, {}}}, lease.proof(),
                     {gyldan::generations::SegmentSize::smallest().bytes()});
        std::cout << database.uuid().text() << '\n'
                  << f::detail::raw(gyldan::generations::SegmentSize::smallest().bytes()) << '\n';
        return 0;
    } catch (const std::exception &error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
