#include <filesystem>
#include <iostream>
#include <string>
#include <type_traits>
#include <gyldan/shared/unit_files.h>
#include <gyldan/mapped/segment_files.h>
#include <gyldan/shared/discovery.h>
#include <gyldan/shared/authority.h>
#include <gyldan/shared/database.h>

namespace s = gyldan::shared;
namespace f = gyldan::files;
namespace c = gyldan::core;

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
                auto layers = selected.source->anchor.layers();
                const auto publisher = std::ranges::find(layers, unit->id, &c::LayerChange::handle);
                if (publisher == layers.end()) {
                    throw std::invalid_argument("fixture binding lacks publisher ancestry");
                }
                publisher->change = next_change;
                target_schema.anchor = c::Version(std::move(layers));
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
        session->commit(unit, endpoint, [](const Txn &) {
            return std::shared_ptr<const void>{};
        });
        session->close_session();
        return step.id;
    }
};
} // namespace gyldan::engine::detail

void publish_fixture_transition(const std::filesystem::path &path, c::Uuid database_id,
                                c::Uuid subject, std::string manifest,
                                gyldan::engine::detail::FixtureTransition transition) {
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
    const auto migration = gyldan::engine::detail::MigrationFixtureAccess::publish(
        native.engine, std::move(journal), native.factory.control()->guard(s::ViewUse::retained),
        subject, std::move(manifest), transition);
    std::cout << migration.text() << '\n';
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
        if (command == "publish-split" || command == "publish-combine") {
            if (argc != 6 || !is_fixture_directory(root)) {
                return 4;
            }
            const auto manifest = decoded(argv[5]);
            using gyldan::engine::detail::FixtureTransition;
            publish_fixture_transition(
                path, c::Uuid::parse(argv[3]), c::Uuid::parse(argv[4]),
                std::string(reinterpret_cast<const char *>(manifest.data()), manifest.size()),
                command == "publish-split" ? FixtureTransition::split : FixtureTransition::combine);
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
