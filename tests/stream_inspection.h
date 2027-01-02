// Test oracle. Compare normalized logical transactions without comparing
// physical positions, which necessarily change when metadata pages appear.
#pragma once
#include <gyldan/core/transaction_stream_legacy.h>
#include <gyldan/shared/stream_workspace.h>
#include <gyldan/shared/stream_scan.h>

namespace stream_inspection {
using namespace gyldan;
namespace ss = shared::stream;
namespace es = engine::stream;

inline void document(base::ByteView bytes) {
    constexpr char digits[] = "0123456789abcdef";
    for (auto byte : bytes) {
        std::cout << digits[byte >> 4] << digits[byte & 15];
    }
    std::cout << '\n';
}

inline void print(const es::Change &change) {
    std::cout << "model " << change.commit().attempt.text() << '\n';
    document(change.opening().encoded());
    auto records = change.operations().open();
    while (auto row = records->next()) {
        document(row->record.encoded());
    }
    auto body = core::stream::encode_metadata(change.commit(), change.metadata(), document);
    document(body);
}

// Deliberately bypass live default admission for a source written with
// nondefault decode limits. Only invoked on an isolated fixture catalog.
inline void oversized(files::DiskFolder &folder, core::Uuid database) {
    const auto id = shared::DatabaseId::from_uuid(database);
    const auto selected = shared::Discovery(folder).select(shared::DatabaseSelector::by_id(id));
    const auto &root = selected.root_journal();
    const auto unit = root.header.unit;
    auto lease = shared::Authority(folder).unit(id, unit);
    auto proof = lease.proof();
    const files::SystemProcess process;
    const auto reopen = [&] { return folder.open(root.name, {files::FileAccess::read_write}); };
    using Traits = journal::JournalTraits<files::DiskFile, decltype(proof),
                                         files::SystemProcess, decltype(reopen)>;
    auto writer = journal::JournalWriter<Traits>::open(reopen(), proof, process, reopen);
    const auto after = core::ChangeNumber::before_first();
    const auto opening = core::Records::begin(unit.uuid(), core::Version::compose({unit.uuid(), after}));
    const auto record = core::Records::set_store("large", core::Key::none(),
        core::Value::string(std::string(8388609, 'a')));
    const auto terminal = core::Commits::make(after.next(), after,
        {{core::OperationNumber::first(), core::ReplayEffect::effective}}, {}, {});
    auto tx = writer.begin(journal::TransactionId::from_uuid(files::SystemUuidSource{}.next()));
    tx.add(opening.encoded());
    tx.add(record.encoded());
    tx.commit(terminal.encoded());
}

inline void inspect(files::DiskFolder &folder, bool candidate) {
    using Count = base::ByteCount;
    auto &pool = ss::ProcessBudget::process({Count::mebibytes(2048), Count::mebibytes(64),
                                             Count::mebibytes(1), Count::mebibytes(128),
                                             Count::mebibytes(768)});
    ss::ScratchVolume volume(Count::mebibytes(512));
    ss::Admission admission(folder, pool, volume,
                            ss::ScratchLimits{Count::mebibytes(192), Count::kibibytes(32)});
    auto names = folder.entries();
    std::ranges::sort(names, {}, [](const auto &name) { return name.native(); });
    for (const auto &name : names) {
        if (std::filesystem::path(name.native()).extension() != ".jrnl") {
            continue;
        }
        auto file = folder.open(name, {files::FileAccess::read_only});
        const auto [common, format] = journal::inspect_header(file);
        const auto owner = common.unit;
        std::cout << "journal " << common.database.uuid().text() << ' ' << owner.uuid().text() << '\n';
        if (!candidate) {
            if (format.records != journal::RecordEncoding::of(5)) {
                throw std::runtime_error("expected v5 input");
            }
            auto reader = journal::JournalReader<files::DiskFile>::open(std::move(file));
            auto scan = reader.for_each_committed([&](const journal::CommittedTransaction &tx) {
                if (tx.records.empty()) {
                    std::cout << "control " << tx.id.uuid().text() << '\n';
                    document(tx.commit_body);
                    return;
                }
                std::vector<core::Record> records;
                for (const auto &bytes : tx.records) {
                    records.push_back(core::decode_record(bytes));
                }
                print(*core::stream::from_encoding5(owner.uuid(), std::make_shared<core::RecordedUnit>(
                    tx.id.uuid(), std::move(records), core::decode_commit(tx.commit_body))));
            });
            if (scan.end != journal::JournalEnd::clean) {
                throw std::runtime_error("bad input");
            }
            continue;
        }
        std::optional<shared::JournalPublication> last;
        auto scan = ss::scan_changes(std::move(file), admission, owner,
            common.role == catalog::FileRole::root_journal, [&](ss::Captured captured) {
                if (last && last->encode() != captured.before.encode()) {
                    throw std::runtime_error("broken commit chain");
                }
                last = captured.end;
                if (auto control = std::get_if<es::Control>(&captured.content)) {
                    std::cout << "control " << control->attempt.text() << '\n';
                    document(control->body);
                    return;
                }
                auto change = std::get<std::shared_ptr<const es::Change>>(captured.content);
                auto scratch = admission.acquire(es::Purpose::recovery, owner.uuid(),
                                                 change->commit().attempt);
                es::WorkspaceReplayResolver resolver(change, [](const auto &) {});
                const auto resolved = resolver.validate(*change, *scratch);
                print(*resolved);
                auto effects = resolved->effects().open();
                while (effects->next()) {}
            });
        if (scan.end != journal::JournalEnd::clean || !volume.allocated().is_zero()) {
            throw std::runtime_error("bad conversion or retained scratch");
        }
        if (last) {
            const auto tail = ss::scan_changes(folder.open(name, {files::FileAccess::read_only}),
                admission, owner, common.role == catalog::FileRole::root_journal,
                [](const auto &) { throw std::runtime_error("duplicate tail"); }, last);
            if (tail.end != journal::JournalEnd::clean) {
                throw std::runtime_error("bad resume");
            }
        }
    }
}
} // namespace stream_inspection
