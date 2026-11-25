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
// This separately built fixture authors one committed transition on disposable
// test storage. The Python extension has no unguarded publication route.
struct MigrationFixtureAccess {
    template <class Engine, class Journal>
    static c::Uuid publish_split(Engine &engine, Journal journal,
                                 std::shared_ptr<const c::ViewGuard> guard, c::Uuid subject,
                                 std::string manifest) {
        const auto session =
            engine.make_session(f::SystemUuidSource{}, std::move(journal), std::move(guard));
        const auto unit = session->database->root;
        if (!unit) {
            throw std::invalid_argument("split fixture requires a committed root");
        }
        const auto root = session->root(unit->label);
        const auto endpoint = session->endpoint(unit, {});
        const auto view = session->read(unit, *endpoint).committed();
        using View = std::remove_cvref_t<decltype(view)>;

        const auto graph = migration::capture_graph(view, view.visible_concepts());
        const auto *old = migration::descriptor(graph, subject);
        if (!old || !migration::binding(old, "duration_seconds")) {
            throw std::invalid_argument("missing split fixture source schema");
        }
        auto target = *old;
        std::erase_if(target.properties, [](const auto &property) {
            return property.name == "duration_seconds";
        });
        for (const auto *name : {"whole_minutes", "remaining_seconds"}) {
            target.properties.push_back({session->next(), name, c::PropertyType::number,
                                         c::Required::required, {}, {}});
        }
        const std::string source =
            "class SplitDuration:\n"
            "    def migrator(self, old, new):\n"
            "        if old.duration_seconds < 0:\n"
            "            raise ValueError('duration must be nonnegative')\n"
            "        new.whole_minutes, new.remaining_seconds = divmod(old.duration_seconds, 60)\n";
        const auto prepared = root.prepare_schema_change({
            subject, "fixture_split_duration", {target},
            c::PythonMigrationScript{source, "SplitDuration", std::move(manifest),
                                     c::migration_encoding::digest(source)},
            {}, {}, {}, c::ValidatorRetention::retain_existing});
        const auto &capture =
            dynamic_cast<const migration::Prepared<View> &>(*prepared.state());
        const auto pin = std::ranges::find_if(capture.views, [&](const auto &item) {
            return item.topology.handle == unit->id;
        });
        if (pin == capture.views.end() || !pin->source || !pin->target || !pin->issues.empty()) {
            throw std::invalid_argument("incomplete split fixture schema");
        }
        auto after = *pin->target;
        auto layers = pin->source->anchor.layers();
        layers.front().change = layers.front().change.next();
        after.anchor = c::Version(std::move(layers));
        const migration::StoredBinding binding{
            session->next(), unit->id, *pin->source, after, pin->source->anchor,
            migration::BindingRole::publisher, false, capture.topology_digest(),
            c::migration_encoding::digest("fixture scan")};
        const migration::StoredTransition step{
            capture.migration, subject, capture.proposal().name, *pin->source, after,
            capture.proposal().script, {}, {}, {}, capture.proposal().validator_policy,
            {binding}, c::migration_encoding::digest("fixture assessment")};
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
        session->commit(unit, endpoint);
        session->close_session();
        return step.id;
    }
};
} // namespace gyldan::engine::detail

void publish_split(const std::filesystem::path &path, c::Uuid database_id, c::Uuid subject,
                   std::string manifest) {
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
    const auto migration = gyldan::engine::detail::MigrationFixtureAccess::publish_split(
        native.engine, std::move(journal), native.factory.control()->guard(s::ViewUse::retained),
        subject, std::move(manifest));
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
        if (std::string_view(argv[1]) == "publish-split") {
            if (argc != 6 || !is_fixture_directory(root)) {
                return 4;
            }
            const auto manifest = decoded(argv[5]);
            publish_split(path, c::Uuid::parse(argv[3]), c::Uuid::parse(argv[4]),
                          std::string(reinterpret_cast<const char *>(manifest.data()),
                                      manifest.size()));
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
