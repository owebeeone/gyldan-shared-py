#include "journal_legacy_catalog.h"
#include "upgrade_spool.h"
#include <charconv>
#include <exception>
#include <filesystem>
#include <iostream>
#include <limits>
#include <map>
#include <set>
#include <string>
#include <tuple>
#include <vector>
#include <gyldan/engine/database.h>
#include <gyldan/core/transaction_stream_legacy.h>
#include <gyldan/shared/native_replay_plan.h>
#include <gyldan/shared/native_replay.h>
#include <gyldan/shared/unit_files.h>

namespace {
using namespace gyldan;
namespace fs = std::filesystem;
using Reader = journal::JournalReader<files::DiskFile>;
using LegacyRanks = std::map<std::tuple<core::Uuid, std::string, core::Key>, std::uint64_t>;
using SourceLease = shared::Authority<files::DiskFolder>::Lease;

// V1 Set omits fields 5-7 and V1 CommitBody omits field 5. Reproduce the source
// encoding before applying the semantic validators to the translated documents.
base::Bytes legacy_set_bytes(const journal_v3::Record &record) {
    taut::Buf out;
    out.map(10);
    out.uint(1);
    out.integer(static_cast<long long>(record.kind));
    for (unsigned field = 2; field <= 10; ++field) {
        out.uint(field);
        if (field == 7) {
            const auto &set = *record.set;
            out.map(4);
            out.uint(1);
            out.bytes(set.instance);
            out.uint(2);
            out.bytes(set.property);
            out.uint(3);
            set.key.to_cbor(out);
            out.uint(4);
            set.value.to_cbor(out);
        } else {
            out.null_();
        }
    }
    return out.encoded_bytes();
}

void require_previous_value_kinds(const journal_v3::Record &record) {
    if ((record.set && record.set->value.kind == taut::ValueKind::Bytes) ||
        (record.set_store && record.set_store->value.kind == taut::ValueKind::Bytes)) {
        throw base::Damaged(base::Damage::unknown_kind, "byte string value in older journal format");
    }
}

enum class SourceEncoding : unsigned { v1 = 1, v2 = 2, v3 = 3, v4 = 4, current = 5 };

template <class Wire>
Wire legacy_wire(const base::Bytes &bytes, const core::DecodeLimits &limits) {
    core::record_detail::Preflight(bytes, limits).run();
    const auto decoded = Wire::try_decode(
        std::string_view(reinterpret_cast<const char *>(bytes.data()), bytes.size()));
    if (!decoded) {
        core::record_detail::fail(decoded.error);
    }
    return decoded.value;
}

core::Record convert_record(const base::Bytes &bytes, const journal_v3::Record &old,
                            SourceEncoding encoding, const journal_upgrade::LegacyCatalog &catalog,
                            core::Uuid owner, core::ChangeNumber change,
                            const std::vector<taut::Layer> &base, core::Uuid origin,
                            LegacyRanks &ranks, const core::DecodeLimits &limits) {
    if (encoding != SourceEncoding::v3) {
        require_previous_value_kinds(old);
    }
    const bool first_set = encoding == SourceEncoding::v1 && old.set;
    if ((first_set ? legacy_set_bytes(old) : core::record_detail::bytes(old)) != bytes) {
        throw base::Damaged(base::Damage::not_canonical);
    }
    taut::Record result{old.kind, old.root, {}, old.close, {}, old.create, old.set, old.remove,
                        old.set_store, {}};
    if (old.child) {
        const auto &child = *old.child;
        if (child.parents.size() != 1) {
            throw base::Damaged(base::Damage::invalid_value, "legacy child parents");
        }
        result.child = taut::Child{child.handle, {{child.parents[0], child.mode,
                                                   catalog.graph(child.version)}}};
    }
    if (old.begin) {
        result.begin = taut::Begin{old.begin->handle, catalog.graph(old.begin->version)};
    }
    if (old.merge) {
        const auto &merge = *old.merge;
        result.merge = taut::Merge{merge.source, merge.destination, catalog.graph(merge.source_version),
                                   catalog.graph(merge.destination_version), true};
    }
    std::optional<std::string> text;
    if (result.set) {
        const auto kind = catalog.kind(core::RecordFields::uuid(result.set->instance), owner,
                                       change, base);
        if (kind) {
            text = catalog.metadata_text(*kind, *result.set);
            if (text) {
                result.set->value.text = *text;
            }
        }
    }
    if (!first_set) {
        return core::Record::from_wire(result, limits);
    }
    const auto &set = *result.set;
    const core::PropertyRef address{core::RecordFields::uuid(set.instance),
                                    std::string(set.property), core::RecordFields::key(set.key)};
    std::optional<core::KeyedPlacement> placement;
    if (set.key.kind != taut::KeyKind::None) {
        if (ranks.size() == std::numeric_limits<std::uint64_t>::max()) {
            throw std::runtime_error("Legacy map key placement exceeds the target range.");
        }
        const auto [rank, inserted] = ranks.try_emplace(
            std::tuple{address.instance, address.property, address.key},
            static_cast<std::uint64_t>(ranks.size()) + 1);
        (void)inserted;
        const core::PlacementToken token{rank->second, origin};
        placement = core::KeyedPlacement{token, core::MapPlacement{token, {}}};
    }
    const auto converted = core::Records::set(address, core::RecordFields::value(set.value),
                                              placement);
    return core::Record::decode(converted.encoded(), limits);
}

journal_v3::CommitBody legacy_commit(const base::Bytes &bytes, const core::DecodeLimits &limits) {
    const auto old = legacy_wire<journal_v3::CommitBody>(bytes, limits);
    if (core::record_detail::bytes(old) != bytes) {
        throw base::Damaged(base::Damage::not_canonical);
    }
    return old;
}

base::Bytes normalized_commit(const base::Bytes &bytes, SourceEncoding encoding) {
    if (encoding != SourceEncoding::v1) {
        return bytes;
    }
    if (bytes.empty() || bytes.front() != 0xa4) {
        throw base::Damaged(base::Damage::not_canonical);
    }
    auto result = bytes;
    result.front() = 0xa5;
    result.insert(result.end(), {5, 0x80});
    return result;
}

core::CommitBody convert_commit(const journal_v3::CommitBody &old,
                                const journal_upgrade::LegacyCatalog &catalog,
                                const core::DecodeLimits &limits) {
    taut::CommitBody result{old.change, old.after_change, old.decisions, old.creations, {}};
    for (const auto &row : old.map_activations) {
        result.map_activations.push_back({row.owner, row.scope, catalog.graph(row.before),
            row.instance, row.concept_id, row.definition, row.property, row.binding_sources, row.entries});
    }
    return core::CommitBody::from_wire(result, limits);
}

using Spool = journal_upgrade::UpgradeSpool<files::DiskFile>;
struct SavedChange {
    core::Uuid transaction;
    shared::JournalPublication before;
    Spool::Ticket bytes;
    core::RecordKind kind;
    std::optional<core::Uuid> merge_source;
    std::optional<Spool::Ticket> replacement;
};

struct History {
    catalog::KnownFile file;
    Spool &spool;
    std::vector<SavedChange> commits;
    std::size_t applied = 0;
    bool header_only = false;

    void save(const shared::NativeChangeRecords &change) {
        const auto validated = engine::validate_change(change);
        const auto &source = validated.header().source;
        const auto ticket = spool.store([&](auto put) {
            put(change.commit.encoded());
            for (const auto &record : change.records) {
                put(record.encoded());
            }
        });
        commits.push_back({change.transaction, change.before, ticket,
                           change.records.front().wire().kind,
                           source ? std::optional(source->layers().front().handle) : std::nullopt,
                           std::nullopt});
    }

    auto restore(const SavedChange &entry) const {
        std::vector<core::Record> records;
        std::optional<core::CommitBody> body;
        spool.load(entry.bytes, [&](const auto &bytes, const auto &limits) {
            if (!body) {
                body = core::decode_commit(bytes, limits);
            } else {
                records.push_back(core::decode_record(bytes, limits));
            }
        });
        return engine::validate_change(shared::NativeChangeRecords{
            file.header.unit.uuid(), entry.transaction, entry.before, std::move(records),
            std::move(body.value())});
    }
};

static_assert(static_cast<unsigned>(SourceEncoding::current) ==
              core::NumericCodec::to_external(core::record_encoding_version));

SourceEncoding supported_encoding(const journal::JournalHeader &format) {
    const auto current = shared::application_journal_header();
    if (format.frames == current.frames && format.records == current.records) {
        return SourceEncoding::current;
    }
    if (shared::is_previous_journal_encoding(format)) {
        if (format.records == journal::RecordEncoding::of(4)) {
            return SourceEncoding::v4;
        }
        if (format.records == journal::RecordEncoding::of(1)) {
            return SourceEncoding::v1;
        }
        return format.records == journal::RecordEncoding::of(2) ? SourceEncoding::v2
                                                                : SourceEncoding::v3;
    }
    throw shared::DatabaseRefused(shared::Refusal::unsupported_format);
}

journal::JournalHeader source_format(files::DiskFolder &folder, const catalog::KnownFile &known) {
    auto file = folder.open(known.name, {files::FileAccess::read_only});
    if (file.physical() != known.physical) {
        throw shared::DatabaseRefused(shared::Refusal::files_replaced, known.header.unit,
                                      known.header.file);
    }
    const auto [common, format] = journal::inspect_header(file);
    if (common != known.header) {
        throw shared::DatabaseRefused(shared::Refusal::journal_mismatch, known.header.unit,
                                      known.header.file);
    }
    return format;
}

History read_history(files::DiskFolder &folder, catalog::KnownFile known, SourceEncoding encoding,
                     const journal_upgrade::LegacyCatalog &catalog, LegacyRanks &ranks,
                     const shared::Options &options, shared::detail::StructuralIndex &index,
                     Spool &spool) {
    if (supported_encoding(source_format(folder, known)) != encoding) {
        throw std::runtime_error("Source database mixes journal record formats across its handles.");
    }
    const auto owner = known.header.unit;
    const auto origin = known.header.database.uuid();
    const auto &limits = options.replay_decode_limits;
    const auto &pending_limits = options.journal_pending_limits;
    auto reader = Reader::open(folder.open(known.name, {files::FileAccess::read_only}),
                               pending_limits);
    History result{std::move(known), spool, {}};
    const auto beginning = reader.beginning_position();
    shared::JournalPublication mark{beginning, {}};
    const auto ended = reader.for_each_committed(
        [&](const journal::CommittedTransaction &transaction) {
            if (encoding == SourceEncoding::current && transaction.records.empty()) {
                if (result.file.header.role != catalog::FileRole::root_journal) {
                    throw base::Damaged(base::Damage::inconsistent);
                }
                index.apply(transaction.commit_body);
                mark = {transaction.end, transaction.id};
                return;
            }
            const auto decoded = [&] {
                if (encoding >= SourceEncoding::v4) {
                    return shared::decode_change(transaction, owner, mark, limits);
                }
                std::vector<core::Record> records;
                records.reserve(transaction.records.size());
                std::size_t pending_charge = 0;
                bool decoding_commit = false;
                try {
                    decoding_commit = true;
                    const auto buffer = normalized_commit(transaction.commit_body, encoding);
                    const auto old_commit = legacy_commit(buffer, limits);
                    auto commit = convert_commit(old_commit, catalog, limits);
                    decoding_commit = false;
                    std::vector<taut::Layer> base;
                    for (const auto &bytes : transaction.records) {
                        auto old = legacy_wire<journal_v3::Record>(bytes, limits);
                        if (old.begin) {
                            base = old.begin->version;
                        } else if (old.merge) {
                            base = old.merge->destination_version;
                        }
                        const auto change = core::RecordFields::change(
                            old_commit.change.value_or(old_commit.after_change));
                        auto record = convert_record(bytes, old, encoding, catalog, owner.uuid(),
                                                     change, base, origin, ranks, limits);
                        // Translated records can grow enough to exceed the writer's budget.
                        const auto charge =
                            record.encoded().size() + journal::detail::pending_record_overhead;
                        pending_charge = journal::detail::charge_pending_records(
                            pending_charge, charge, pending_limits);
                        records.push_back(std::move(record));
                    }
                    return shared::NativeChangeRecords{
                        owner.uuid(), transaction.id.uuid(), mark, std::move(records),
                        std::move(commit)};
                } catch (const core::DecodeBudgetExceeded &error) {
                    throw shared::JournalDecodeRefused(error, decoding_commit, owner,
                                                       transaction.id.uuid(), transaction.end);
                }
            }();
            result.save(decoded);
            mark = {transaction.end, transaction.id};
        },
        journal::OutcomeRetention::discard);
    if (ended.end == journal::JournalEnd::damaged) {
        throw journal::JournalDamaged(ended.found, ended.good_end);
    }
    result.header_only = ended.end == journal::JournalEnd::clean && ended.good_end == beginning;
    return result;
}

struct MemoryStorage {
    using Storage = engine::UnitStorage<generations::GenerationStore<>>;
    generations::SegmentSize capacity;
    base::TreeLayout layout;

    Storage make(core::Uuid) const {
        return Storage(std::make_shared<generations::GenerationStore<>>(capacity), layout);
    }
};

using Engine = engine::BasicDatabase<MemoryStorage>;

class ReplayConversion {
    using Receiver = Engine::BasicReplayReceiver<shared::NativeMarkEncoding>;
    Receiver receiver_;
    SourceEncoding encoding_;
    core::DecodeLimits limits_;
    std::optional<core::CommitBody> converted_;

    // Existing legacy keys have the same deterministic authored placement
    // in every snapshot. A binding activation records these placements in
    // the v2 evidence expected by ordinary replay.
    static std::vector<core::MapActivation> activations(const Receiver::Candidate &candidate) {
        std::vector<core::MapActivation> result;
        if (!candidate.base || !candidate.header.change) {
            return result;
        }
        const auto &before = *candidate.base;
        const auto change = *candidate.header.change;
        const auto after = before.prospective_publication(change, candidate.creations,
                                                          candidate.writes, candidate.stores);
        for (const auto &[instance, property] : after.keyed_collections()) {
            const auto binding = after.activation_binding(before, instance, property);
            if (!binding || !after.needs_map_activation_rows(before, instance, property)) {
                continue;
            }
            const auto owner = candidate.header.handle;
            core::MapActivation activation{{owner, change}, owner, before.version(), instance,
                                           *binding, property, {}};
            for (const auto &key : after.keys(instance, property)) {
                const auto slot = after.resolve_slot(instance, property, key);
                if (!slot.placement || !slot.placement->authored) {
                    throw base::Damaged(base::Damage::missing, "legacy key placement");
                }
                activation.entries.push_back({key, slot.placement->incarnation,
                                              *slot.placement->authored});
            }
            std::ranges::sort(activation.entries, {}, [](const auto &row) {
                return row.placement.token;
            });
            result.push_back(std::move(activation));
        }
        std::ranges::sort(result, [](const auto &left, const auto &right) {
            return std::tie(left.scope, left.instance, left.binding.definition, left.property) <
                   std::tie(right.scope, right.instance, right.binding.definition, right.property);
        });
        return result;
    }

  public:
    ReplayConversion(core::Uuid database, SourceEncoding encoding, const shared::Options &options)
        : receiver_(Engine(database, MemoryStorage{shared::segment_size(options),
                                                   shared::tree_layout(options)}),
                    shared::NativeMarkEncoding{},
                    Engine::ReplayMode::fresh, Engine::ChildReplayPolicy::full),
          encoding_(encoding), limits_(options.replay_decode_limits) {}

    auto prepare(const engine::BasicReplayHeader<shared::JournalPublication> &header) {
        return receiver_.prepare(header);
    }

    void apply(Receiver::Candidate &candidate, const core::Record &record,
               std::optional<core::OperationNumber> operation) {
        receiver_.apply(candidate, record, operation);
    }

    void publish(Receiver::Candidate &candidate) {
        const auto evidence = encoding_ == SourceEncoding::v1
            ? activations(candidate) : std::vector<core::MapActivation>{};
        if (!evidence.empty()) {
            candidate.header.commit = core::Commits::with_activations(candidate.header.commit,
                                                                     evidence);
        }
        const auto checked = [&] {
            try {
                return core::decode_commit(candidate.header.commit.encoded(), limits_);
            } catch (const core::DecodeBudgetExceeded &error) {
                throw shared::JournalDecodeRefused(
                    error, true, catalog::UnitId::from_uuid(candidate.header.handle),
                    candidate.header.transaction);
            }
        }();
        receiver_.publish(candidate);
        converted_ = checked;
    }

    void abort(Receiver::Candidate &candidate) noexcept {
        receiver_.abort(candidate);
    }

    void convert(std::map<core::Uuid, History> &units, core::Uuid root) {
        if (units.size() == 1 && units.at(root).commits.empty()) {
            return;
        }
        std::map<core::Uuid, std::size_t> pending_merges;
        for (const auto &[id, history] : units) {
            (void)id;
            for (const auto &commit : history.commits) {
                if (commit.merge_source) {
                    ++pending_merges[*commit.merge_source];
                }
            }
        }
        std::set<std::pair<core::Uuid, core::ChangeNumber>> published;
        while (true) {
            bool advanced = false;
            bool waiting = false;
            for (auto &[id, history] : units) {
                if (history.applied == history.commits.size()) {
                    continue;
                }
                waiting = true;
                auto &saved = history.commits[history.applied];
                const auto commit = history.restore(saved);
                const auto &header = commit.header();
                // A source's last numbered coordinate remains visible after
                // Close, but every recorded merge used the source before Close.
                if (header.kind == engine::ReplayKind::close && pending_merges[header.handle]) {
                    continue;
                }
                if (!std::ranges::all_of(receiver_.required_dependencies(header),
                                         [&](auto dependency) {
                                             return published.contains({dependency.handle,
                                                                        dependency.change});
                                         })) {
                    continue;
                }
                if (header.kind == engine::ReplayKind::root && header.handle != root) {
                    throw base::Damaged(base::Damage::inconsistent, "legacy root journal");
                }
                engine::apply_change(*this, commit);
                if (header.source) {
                    --pending_merges.at(header.source->layers().front().handle);
                }
                if (converted_->encoded() != commit.recorded_change().commit.encoded()) {
                    saved.replacement = history.spool.store(
                        [&](auto put) { put(converted_->encoded()); });
                }
                ++history.applied;
                converted_.reset();
                if (header.kind == engine::ReplayKind::root ||
                    header.kind == engine::ReplayKind::child) {
                    published.insert({header.handle, core::ChangeNumber::before_first()});
                } else if (header.change) {
                    published.insert({header.handle, *header.change});
                }
                advanced = true;
            }
            if (!waiting) {
                break;
            }
            if (!advanced) {
                throw base::Damaged(base::Damage::missing, "legacy journal dependencies");
            }
        }
        (void)receiver_.finish();
    }
};

template <class Write>
void with_writer(files::DiskFolder &folder, const catalog::CommonHeader &header,
                 catalog::DatabaseStem stem, const journal::PendingLimits &pending_limits,
                 Write write, journal::JournalHeader format = shared::application_journal_header()) {
    const catalog::NamingContext name{std::move(stem),
                                      {header.database, header.unit, header.parents}};
    catalog::Catalog<catalog::CatalogTraits<files::DiskFolder>> catalog(
        folder, shared::discovery_kind_readers());
    auto created = journal::create_journal(catalog, name, header, format);
    if (created.outcome != files::Creation::created) {
        throw std::runtime_error("Destination journal name already exists.");
    }
    auto authority = shared::Authority(folder).unit(header.database, header.unit);
    auto proof = authority.proof();
    const files::SystemProcess process;
    const auto reopen = [&folder, &created] {
        return folder.open(created.name, {files::FileAccess::read_write});
    };
    using Traits = journal::JournalTraits<files::DiskFile, decltype(proof),
                                         files::SystemProcess, decltype(reopen)>;
    auto writer = journal::JournalWriter<Traits>::open(
        reopen(), proof, process, reopen, {.pending_limits = pending_limits});
    const auto control = [&](const auto &intent, shared::detail::IntentState state) {
        auto tx = writer.begin(journal::TransactionId::from_uuid(files::SystemUuidSource{}.next()));
        tx.commit(shared::detail::StructuralIndex::encode(intent, state));
    };
    write(writer, control);
}

void write_history(files::DiskFolder &folder, const History &history,
                   catalog::DatabaseStem stem, const journal::PendingLimits &pending_limits,
                   const std::map<core::Uuid, History> &histories) {
    const auto &header = history.file.header;
    with_writer(folder, header, stem, pending_limits, [&](auto &writer, const auto &control) {
        const auto structural = [](const auto &change) {
            const auto kind = change.records.front().wire().kind;
            return kind == core::RecordKind::Child || kind == core::RecordKind::Merge;
        };
        for (const auto &saved : history.commits) {
            const auto validated = history.restore(saved);
            const auto &commit = validated.recorded_change();
            std::optional<shared::detail::StructuralIntent> intent;
            if (header.role == catalog::FileRole::root_journal && structural(commit)) {
                intent = shared::detail::StructuralIntent::from(header.unit.uuid(), commit.transaction,
                                                               commit.records.front());
                control(*intent, shared::detail::IntentState::pending);
            }
            auto attempt = writer.begin(journal::TransactionId::from_uuid(commit.transaction));
            for (const auto &record : commit.records) {
                attempt.add(record.encoded());
            }
            auto body = commit.commit;
            if (saved.replacement) {
                history.spool.load(*saved.replacement, [&](const auto &bytes, const auto &limits) {
                    body = core::decode_commit(bytes, limits);
                });
            }
            (void)attempt.commit(body.encoded());
            if (intent) {
                control(*intent, shared::detail::IntentState::committed);
            }
        }
        // The destination is private until the entire catalog has been written.
        if (header.role == catalog::FileRole::root_journal) {
            for (const auto &[owner, other] : histories) {
                if (owner == header.unit.uuid()) {
                    continue;
                }
                for (const auto &saved : other.commits) {
                    if (saved.kind != core::RecordKind::Child && saved.kind != core::RecordKind::Merge) {
                        continue;
                    }
                    const auto change = other.restore(saved);
                    const auto &commit = change.recorded_change();
                    if (structural(commit)) {
                        const auto intent = shared::detail::StructuralIntent::from(
                            owner, commit.transaction, commit.records.front());
                        control(intent, shared::detail::IntentState::pending);
                        control(intent, shared::detail::IntentState::committed);
                    }
                }
            }
        }
    });
}

void copy_journal(files::DiskFolder &source, files::DiskFolder &destination,
                  const catalog::KnownFile &known, bool upgrade_kind = false) {
    auto input = source.open(known.name, {files::FileAccess::read_only});
    if (input.physical() != known.physical) {
        throw shared::DatabaseRefused(shared::Refusal::files_replaced, known.header.unit,
                                      known.header.file);
    }
    const auto copied = destination.create(known.name, [&](auto &output) {
        const auto size = base::NumberAccess::raw(input.length());
        constexpr std::uint64_t block_size = 1U << 20;
        std::uint64_t offset = 0;
        if (upgrade_kind) {
            // Framing, file identity and checkpoint offsets are identical in v4.
            // Only replace the journal kind header, including its own checksum.
            const auto header = journal::encode_header(shared::application_journal_header());
            offset = base::NumberAccess::raw(known.layout.body);
            if (known.common_bytes.size() + header.size() != offset || offset > size) {
                throw base::Damaged(base::Damage::inconsistent, "journal header layout");
            }
            output.append(known.common_bytes);
            output.append(header);
        }
        while (offset != size) {
            const auto count = std::min(size - offset, block_size);
            const auto bytes = input.read(base::ByteOffset::at(offset), base::ByteCount::bytes(count));
            if (bytes.size() != count) {
                throw base::Damaged(base::Damage::cut_short, "source journal copy");
            }
            output.append(bytes);
            offset += count;
        }
    });
    if (copied != files::Creation::created) {
        throw std::runtime_error("Destination journal name already exists.");
    }
}

std::optional<SourceLease> lock_source(files::DiskFolder &folder, catalog::DatabaseId id,
                                       const fs::path &storage, bool offline_copy) {
    const auto lock = catalog::open_lock_file_of(id);
    const auto lock_path = storage / fs::path(lock.text());
    const auto status = fs::symlink_status(lock_path);
    if (!fs::exists(status)) {
        if (offline_copy) {
            return std::nullopt;
        }
        throw std::runtime_error("Source database lock is missing. Use --offline-copy for a "
                                 "complete, offline journal set.");
    }
    if (!fs::is_regular_file(status)) {
        throw std::runtime_error("Source database lock is not a regular file.");
    }
    return shared::Authority(folder).open(id, files::LockHold::alone);
}

using Discovery = shared::Discovery<files::DiskFolder>;

std::vector<catalog::DatabaseId> databases(const Discovery &discovery,
                                          const std::optional<catalog::DatabaseStem> &stem) {
    if (stem) {
        return {discovery.select(shared::DatabaseSelector::by_stem(*stem)).database().database()};
    }
    const auto inventory = discovery.scan();
    if (!inventory.unassigned().empty()) {
        throw shared::DatabaseRefused(shared::Refusal::journal_invalid);
    }
    std::vector<catalog::DatabaseId> ids;
    for (const auto &database : inventory.databases()) {
        ids.push_back(database.database());
    }
    if (ids.empty()) {
        throw shared::DatabaseRefused(shared::Refusal::no_database);
    }
    std::ranges::sort(ids);
    return ids;
}

struct ConvertedDatabase {
    catalog::DatabaseStem stem;
    std::optional<std::string> root_label;
    SourceEncoding encoding;
};

// Only used for a private eager-rebuild destination. The normal writable
// recovery path validates the model before the CLI publishes this directory.
// Keep structural information only. A child can sort before its owner, so
// visit registrations in ownership order rather than in file name order.
ConvertedDatabase stage_four(files::DiskFolder &source, files::DiskFolder &destination,
                             const Discovery &discovery, catalog::DatabaseId id,
                             const shared::Options &options) {
    const auto selected = discovery.select(shared::DatabaseSelector::by_id(id));
    const auto root = selected.root_journal();
    const auto stem = selected.naming_stem();
    std::optional<std::string> label;
    std::map<catalog::UnitId, catalog::KnownFile> units;
    for (const auto &file : selected.database().files()) {
        if (file.header.role != catalog::FileRole::root_journal &&
            file.header.role != catalog::FileRole::unit_journal) {
            continue;
        }
        if (!units.emplace(file.header.unit, file).second) {
            throw shared::DatabaseRefused(shared::Refusal::role_conflict, file.header.unit);
        }
        auto format = source_format(source, file);
        if (supported_encoding(format) != SourceEncoding::v4) {
            throw std::runtime_error("Source database mixes journal record formats across its handles.");
        }
        format.records = shared::application_journal_header().records;
        if (format != shared::application_journal_header()) {
            throw shared::DatabaseRefused(shared::Refusal::journal_mismatch, file.header.unit);
        }
    }
    std::vector pending{root.header.unit};
    std::set adopted{root.header.unit};
    with_writer(destination, root.header, stem, options.journal_pending_limits,
                [&](auto &writer, const auto &control) {
        for (std::size_t index = 0; index < pending.size(); ++index) {
            const auto owner = pending[index];
            const auto &known = units.at(owner);
            const bool main = owner == root.header.unit;
            if (!main) {
                (void)selected.journal_chain(owner);
                copy_journal(source, destination, known, true);
            }
            auto reader = Reader::open(source.open(known.name, {files::FileAccess::read_only}),
                                       options.journal_pending_limits);
            shared::JournalPublication mark{reader.beginning_position(), {}};
            const auto end = reader.for_each_committed([&](const journal::CommittedTransaction &tx) {
                if (tx.records.empty()) {
                    throw base::Damaged(base::Damage::missing, "records 4 transaction");
                }
                const auto first = [&] {
                    try {
                        return core::Record::decode(tx.records.front(), options.replay_decode_limits);
                    } catch (const core::DecodeBudgetExceeded &error) {
                        throw shared::JournalDecodeRefused(error, false, owner, tx.id.uuid(), tx.end);
                    }
                }();
                const auto kind = first.wire().kind;
                std::optional<shared::detail::StructuralIntent> intent;
                if (kind == core::RecordKind::Child || kind == core::RecordKind::Merge ||
                    kind == core::RecordKind::Root) {
                    const auto change = shared::decode_change(tx, owner, mark, options.replay_decode_limits);
                    if (kind == core::RecordKind::Root) {
                        if (!main || label || mark.previous) {
                            throw base::Damaged(base::Damage::inconsistent, "root publication");
                        }
                        label = std::string(first.wire().root->name);
                    } else {
                        intent = shared::detail::StructuralIntent::from(owner.uuid(), change.transaction, first);
                    }
                }
                if (kind == core::RecordKind::Child) {
                    const auto &birth = *first.wire().child;
                    const auto child = catalog::UnitId::from_uuid(core::RecordFields::uuid(birth.handle));
                    if (!units.contains(child)) {
                        throw shared::DatabaseRefused(shared::Refusal::journal_missing, child);
                    }
                    std::vector<catalog::UnitId> parents;
                    for (const auto &link : birth.links) {
                        parents.push_back(catalog::UnitId::from_uuid(core::RecordFields::uuid(link.parent)));
                    }
                    if (parents.empty() || parents.front() != owner ||
                        !adopted.insert(child).second || parents != units.at(child).header.parents) {
                        throw base::Damaged(base::Damage::inconsistent, "committed child adoption");
                    }
                    pending.push_back(child);
                }
                if (intent) {
                    control(*intent, shared::detail::IntentState::pending);
                }
                if (main) {
                    auto attempt = writer.begin(tx.id);
                    for (const auto &record : tx.records) {
                        attempt.add(record);
                    }
                    attempt.commit(tx.commit_body);
                }
                if (intent) {
                    control(*intent, shared::detail::IntentState::committed);
                }
                mark = {tx.end, tx.id};
            }, journal::OutcomeRetention::discard);
            if (end.end == journal::JournalEnd::damaged) {
                throw journal::JournalDamaged(end.found, end.good_end);
            }
            if (main && mark.previous && !label) {
                throw base::Damaged(base::Damage::missing, "root publication");
            }
        }
    });
    for (const auto &[unit, file] : units) {
        if (!adopted.contains(unit)) {
            auto reader = Reader::open(source.open(file.name, {files::FileAccess::read_only}),
                                       options.journal_pending_limits);
            const auto end = reader.for_each_committed([](const auto &) {}, journal::OutcomeRetention::discard);
            if (end.end != journal::JournalEnd::clean || end.good_end != reader.beginning_position()) {
                throw base::Damaged(base::Damage::missing, "adoption for child journal history");
            }
        }
    }
    return {stem, label, SourceEncoding::v4};
}

// Internal conversion gate only. Keep the v5 source unit resident until its
// streamed destination terminal is durable. No physical pending payload vectors.
ConvertedDatabase stage_six(files::DiskFolder &source, files::DiskFolder &destination,
                            const Discovery &discovery, catalog::DatabaseId id,
                            const shared::Options &options) {
    const auto selected = discovery.select(shared::DatabaseSelector::by_id(id));
    const auto root = selected.root_journal();
    const auto stem = selected.naming_stem();
    auto target = shared::application_journal_header();
    target.records = journal::RecordEncoding::of(6);
    std::map<catalog::UnitId, catalog::KnownFile> units;
    for (const auto &file : selected.database().files()) {
        if (file.header.role != catalog::FileRole::root_journal &&
            file.header.role != catalog::FileRole::unit_journal) {
            continue;
        }
        if (!units.emplace(file.header.unit, file).second) {
            throw shared::DatabaseRefused(shared::Refusal::role_conflict, file.header.unit);
        }
        if (source_format(source, file) != shared::application_journal_header()) {
            throw std::runtime_error("--candidate-v6 requires encoding 5 on every journal.");
        }
    }
    const auto open = [&](const catalog::KnownFile &known) {
        auto file = source.open(known.name, {files::FileAccess::read_only});
        if (file.physical() != known.physical) {
            throw shared::DatabaseRefused(shared::Refusal::files_replaced, known.header.unit,
                                          known.header.file);
        }
        return Reader::open(std::move(file), options.journal_pending_limits);
    };
    const auto clean = [](const journal::JournalEnded &end) {
        if (end.end == journal::JournalEnd::damaged) {
            throw journal::JournalDamaged(end.found, end.good_end);
        }
        if (end.end != journal::JournalEnd::clean) {
            throw std::runtime_error("Reopen the source writable to settle its journal tail.");
        }
    };
    shared::detail::StructuralIndex index;
    shared::detail::StructuralSet published;
    clean(open(root).for_each_commit_summary([&](const auto &tx) {
        if (!tx.has_records) {
            index.apply(tx.commit_body);
        }
    }));
    if (!index.pending().empty()) {
        throw std::runtime_error("Reopen the source writable to settle structural publications.");
    }
    std::optional<std::string> label;
    std::vector pending{root.header.unit};
    std::set adopted{root.header.unit};
    for (std::size_t i = 0; i < pending.size(); ++i) {
        const auto owner = pending[i];
        const auto &known = units.at(owner);
        const bool main = owner == root.header.unit;
        if (!main) {
            (void)selected.journal_chain(owner);
        }
        auto reader = open(known);
        shared::JournalPublication mark{reader.beginning_position(), {}};
        with_writer(destination, known.header, stem, options.journal_pending_limits,
                    [&](auto &writer, const auto &) {
            clean(reader.for_each_record_stream([&](const journal::CommitSummary &tx,
                                                     const auto &range) {
                if (!tx.has_records) {
                    if (!main) {
                        throw base::Damaged(base::Damage::inconsistent);
                    }
                    index.require_control(tx.commit_body);
                    writer.begin(tx.id).commit(tx.commit_body);
                    mark = {tx.end, tx.id};
                    return;
                }
                bool in_commit = true;
                bool destination_limits = false;
                try {
                    auto body = core::decode_commit(tx.commit_body, options.replay_decode_limits);
                    in_commit = false;
                    std::vector<core::Record> records;
                    range.located([&](base::ByteView bytes, base::ByteOffset) {
                        records.push_back(core::decode_record(bytes, options.replay_decode_limits));
                    });
                    if (records.empty()) {
                        throw base::Damaged(base::Damage::missing);
                    }
                    shared::require_journal_owner(records.front(), owner, tx.end);
                    shared::NativeChangeRecords change{owner.uuid(), tx.id.uuid(), mark,
                                                        std::move(records), std::move(body)};
                    (void)engine::validate_change(change);
                    const auto &first = change.records.front();
                    const auto kind = first.wire().kind;
                    if (kind == core::RecordKind::Root) {
                        if (!main || label || mark.previous) {
                            throw base::Damaged(base::Damage::inconsistent, "root publication");
                        }
                        label = std::string(first.wire().root->name);
                    }
                    if (kind == core::RecordKind::Child || kind == core::RecordKind::Merge) {
                        if (!published.insert(tx.id.uuid()).second) {
                            throw base::Damaged(base::Damage::inconsistent);
                        }
                        index.require_adoptable(shared::detail::StructuralIntent::from(
                            owner.uuid(), tx.id.uuid(), first));
                    }
                    if (kind == core::RecordKind::Child) {
                        const auto &birth = *first.wire().child;
                        const auto child = catalog::UnitId::from_uuid(core::RecordFields::uuid(birth.handle));
                        if (!index.deleted(child.uuid())) {
                            if (!units.contains(child)) {
                                throw shared::DatabaseRefused(shared::Refusal::journal_missing, child);
                            }
                            std::vector<catalog::UnitId> parents;
                            for (const auto &link : birth.links) {
                                parents.push_back(catalog::UnitId::from_uuid(core::RecordFields::uuid(link.parent)));
                            }
                            if (parents != units.at(child).header.parents || !adopted.insert(child).second) {
                                throw base::Damaged(base::Damage::inconsistent, "committed child adoption");
                            }
                            pending.push_back(child);
                        }
                    }
                    auto converted = core::stream::from_encoding5(owner.uuid(),
                        std::make_shared<core::RecordedUnit>(tx.id.uuid(), std::move(change.records),
                                                             std::move(change.commit)));
                    // Source overrides never relax candidate replay admission.
                    // Use cached structural usage, without a second decode.
                    destination_limits = true;
                    converted->opening().require_decode_limits();
                    auto attempt = writer.begin(tx.id);
                    attempt.add(converted->opening().encoded());
                    auto operations = converted->operations().open();
                    while (auto op = operations->next()) {
                        op->record.require_decode_limits();
                        attempt.add(op->record.encoded());
                    }
                    in_commit = true;
                    auto terminal = core::stream::encode_metadata(converted->commit(),
                        converted->metadata(), [&](base::ByteView page) { attempt.add(page); });
                    attempt.commit(terminal);
                    mark = {tx.end, tx.id};
                } catch (const core::DecodeBudgetExceeded &error) {
                    if (destination_limits) {
                        throw std::runtime_error(
                            "Candidate v6 destination cannot replay transaction " +
                            tx.id.uuid().text() + " within its " +
                            shared::decode_budget_name(error) +
                            ". No destination catalog was published.");
                    }
                    throw shared::JournalDecodeRefused(error, in_commit, owner, tx.id.uuid(), tx.end);
                }
            }));
        }, target);
        if (main && mark.previous && !label) {
            throw base::Damaged(base::Damage::missing, "root publication");
        }
    }
    index.verify_publications(published);
    for (const auto &[unit, file] : units) {
        if (!adopted.contains(unit) && !index.deleted(unit.uuid())) {
            auto reader = open(file);
            auto end = reader.for_each_commit_summary([](const auto &) {});
            clean(end);
            if (end.good_end != reader.beginning_position()) {
                throw base::Damaged(base::Damage::missing, "adoption for child journal history");
            }
        }
    }
    return {stem, label, SourceEncoding::current};
}

struct DatabaseHistory {
    ConvertedDatabase database;
    std::map<core::Uuid, History> histories;
};

void retain_adopted_histories(
    const shared::DiscoverySelection<files::DiskFolder> &selected, core::Uuid root,
    std::map<core::Uuid, History> &histories, const shared::detail::StructuralIndex &index) {
    std::set<core::Uuid> adopted{root};
    std::vector pending{root};
    while (!pending.empty()) {
        const auto id = pending.back();
        pending.pop_back();
        const auto unit = catalog::UnitId::from_uuid(id);
        const auto &history = histories.at(id);
        if (id != root) {
            (void)selected.journal_chain(unit);
        }
        for (const auto &saved : history.commits) {
            if (saved.kind != core::RecordKind::Child) {
                continue;
            }
            const auto commit = history.restore(saved);
            const auto &header = commit.header();
            if (header.kind != engine::ReplayKind::child) {
                continue;
            }
            if (index.deleted(header.handle)) {
                continue;
            }
            const auto child = histories.find(header.handle);
            if (child == histories.end()) {
                throw shared::DatabaseRefused(shared::Refusal::journal_missing,
                                              catalog::UnitId::from_uuid(header.handle));
            }
            std::vector<catalog::UnitId> parents;
            for (const auto &link : commit.recorded_change().records.front().wire().child->links) {
                parents.push_back(catalog::UnitId::from_uuid(core::RecordFields::uuid(link.parent)));
            }
            if (parents.empty() || parents.front() != unit || child->second.file.header.parents != parents ||
                !adopted.insert(header.handle).second) {
                throw base::Damaged(base::Damage::inconsistent, "committed child adoption");
            }
            pending.push_back(header.handle);
        }
    }
    std::erase_if(histories, [&](const auto &entry) {
        if (adopted.contains(entry.first)) {
            return false;
        }
        if (!entry.second.header_only) {
            throw base::Damaged(base::Damage::missing, "adoption for child journal history");
        }
        return true;
    });
}

bool collect_definitions(files::DiskFolder &folder, const catalog::KnownFile &file,
                         SourceEncoding encoding, journal_upgrade::LegacyCatalog &catalog,
                         const shared::Options &options) {
    if (supported_encoding(source_format(folder, file)) != encoding) {
        throw std::runtime_error("Source database mixes journal record formats across its handles.");
    }
    auto reader = Reader::open(folder.open(file.name, {files::FileAccess::read_only}),
                               options.journal_pending_limits);
    bool committed = false;
    const auto end = reader.for_each_committed([&](const journal::CommittedTransaction &txn) {
        committed = true;
        bool in_commit = true;
        try {
            const auto buffer = normalized_commit(txn.commit_body, encoding);
            const auto body = legacy_commit(buffer, options.replay_decode_limits);
            const auto change = body.change ? std::optional(core::RecordFields::change(*body.change))
                                            : std::nullopt;
            const std::set<std::string_view> created(body.creations.begin(), body.creations.end());
            in_commit = false;
            for (const auto &bytes : txn.records) {
                const auto row = legacy_wire<journal_v3::Record>(bytes, options.replay_decode_limits);
                if (row.create && !created.contains(row.create->instance)) {
                    continue;
                }
                catalog.observe(file.header.unit.uuid(), row, change);
            }
        } catch (const core::DecodeBudgetExceeded &error) {
            throw shared::JournalDecodeRefused(error, in_commit, file.header.unit, txn.id.uuid(), txn.end);
        }
    }, journal::OutcomeRetention::discard);
    if (end.end == journal::JournalEnd::damaged) {
        throw journal::JournalDamaged(end.found, end.good_end);
    }
    return committed;
}

// Main's evidence stands in for the journals of deleted handles. The model
// conversion needs those journals, but current records are copied unchanged,
// so this checks every surviving history against the same causal rules.
void validate_survivors(files::DiskFolder &folder,
                        const shared::DiscoverySelection<files::DiskFolder> &selected,
                        catalog::UnitId root, const std::map<core::Uuid, History> &histories,
                        const shared::detail::StructuralIndex &index,
                        const shared::Options &options) {
    const auto lifecycle = std::make_shared<const shared::detail::StructuralIndex>(index);
    const auto lookup = [&](catalog::UnitId unit) {
        auto known = selected.journal_chain(unit).front().journal;
        auto file = folder.open(known.name, {files::FileAccess::read_only});
        return shared::NativeReplayInput<files::DiskFile>{std::move(known), std::move(file),
                                                          options.replay_decode_limits,
                                                          options.journal_pending_limits};
    };
    const auto dependencies = [](const auto &header) {
        return engine::replay_dependencies(header);
    };
    std::vector<catalog::UnitId> requested;
    for (const auto &[id, history] : histories) {
        if (id != root.uuid() && !history.header_only) {
            requested.push_back(catalog::UnitId::from_uuid(id));
        }
    }
    shared::NativeReplaySeeds seeds;
    seeds.structural = lifecycle;
    shared::NativeReplayPlan plan(root, std::span<const catalog::UnitId>(requested), lookup,
                                  dependencies, std::move(seeds));
    plan.validate();
}

DatabaseHistory read_database(files::DiskFolder &folder, const Discovery &discovery,
                              catalog::DatabaseId id, const shared::Options &options, Spool &spool) {
    const auto selected = discovery.select(shared::DatabaseSelector::by_id(id));
    const auto root = selected.root_journal();
    const auto encoding = supported_encoding(source_format(folder, root));
    std::set<catalog::UnitId> units;
    for (const auto &file : selected.database().files()) {
        if (file.header.role == catalog::FileRole::root_journal ||
            file.header.role == catalog::FileRole::unit_journal) {
            units.insert(file.header.unit);
        }
    }
    journal_upgrade::LegacyCatalog legacy(root.header.unit.uuid());
    std::vector<catalog::KnownFile> files;
    std::set<core::Uuid> committed_units;
    LegacyRanks ranks;
    std::map<core::Uuid, History> histories;
    for (const auto unit : units) {
        const auto journals = selected.journals(unit);
        if (journals.size() != 1) {
            throw shared::DatabaseRefused(shared::Refusal::role_conflict, unit);
        }
        files.push_back(journals.front());
        if (encoding < SourceEncoding::v4) {
            if (collect_definitions(folder, files.back(), encoding, legacy, options)) {
                committed_units.insert(unit.uuid());
            }
        }
    }
    for (const auto unit : committed_units) {
        if (!legacy.adopted(unit)) {
            throw base::Damaged(base::Damage::missing, "adoption for child journal history");
        }
    }
    shared::detail::StructuralIndex index;
    for (const auto &file : files) {
        histories.emplace(file.header.unit.uuid(), read_history(folder, file, encoding, legacy,
                                                                ranks, options, index, spool));
    }
    if (encoding == SourceEncoding::current) {
        if (!index.pending().empty()) {
            throw std::runtime_error("Reopen the source writable to settle structural publications.");
        }
        // A journal left by an unfinished deletion stays behind.
        std::erase_if(histories, [&](const auto &entry) { return index.deleted(entry.first); });
        shared::detail::StructuralSet published;
        for (const auto &[owner, history] : histories) {
            for (const auto &saved : history.commits) {
                if (saved.kind != core::RecordKind::Child && saved.kind != core::RecordKind::Merge) {
                    continue;
                }
                const auto change = history.restore(saved);
                const auto &commit = change.recorded_change();
                const auto &record = commit.records.front();
                if (record.wire().kind == core::RecordKind::Child ||
                    record.wire().kind == core::RecordKind::Merge) {
                    if (!published.insert(commit.transaction).second) {
                        throw base::Damaged(base::Damage::inconsistent);
                    }
                    index.require_adoptable(shared::detail::StructuralIntent::from(
                        owner, commit.transaction, record));
                }
            }
        }
        index.verify_publications(published);
    }
    retain_adopted_histories(selected, root.header.unit.uuid(), histories, index);
    if (index.deletions().empty()) {
        ReplayConversion(id.uuid(), encoding, options).convert(histories, root.header.unit.uuid());
    } else {
        validate_survivors(folder, selected, root.header.unit, histories, index, options);
    }
    const auto &commits = histories.at(root.header.unit.uuid()).commits;
    const auto label = commits.empty() ? std::nullopt :
        histories.at(root.header.unit.uuid()).restore(commits.front()).header().root_name;
    return {{selected.naming_stem(), label, encoding}, std::move(histories)};
}

class UpgradeStopped : public std::runtime_error {
  public:
    using std::runtime_error::runtime_error;
};

fs::path distinct_destination(const fs::path &source, const fs::path &storage,
                              const fs::path &requested) {
    const auto parent = fs::canonical(requested.parent_path());
    for (auto ancestor = parent;; ancestor = ancestor.parent_path()) {
        if (fs::equivalent(ancestor, source) || fs::equivalent(ancestor, storage)) {
            throw UpgradeStopped("Choose a destination outside the source catalog.");
        }
        if (ancestor == ancestor.parent_path()) {
            break;
        }
    }
    return parent / requested.filename();
}

std::vector<ConvertedDatabase> upgrade(const fs::path &requested_source,
                                      const fs::path &requested_destination,
                                      const std::optional<catalog::DatabaseStem> &stem,
                                      const shared::Options &options, bool offline_copy, bool eager,
                                      bool candidate) {
    (void)shared::tree_layout(options);
    const auto source = fs::canonical(requested_source);
    const auto storage = fs::canonical(source / ".gyldan");
    const auto destination = distinct_destination(source, storage, requested_destination);
    files::DiskFolders folders;
    auto folder = folders.open(files::FolderPath::from_native(storage));
    const Discovery discovery(folder);
    const auto ids = databases(discovery, stem);
    std::vector<SourceLease> leases;
    for (const auto id : ids) {
        // Classify the selected root before requesting potentially missing
        // lock files in an unknown or damaged database.
        const auto selected = discovery.select(shared::DatabaseSelector::by_id(id));
        const auto format = supported_encoding(source_format(folder, selected.root_journal()));
        if (candidate && format != SourceEncoding::current) {
            throw UpgradeStopped("--candidate-v6 requires encoding 5.");
        }
        eager = eager && format == SourceEncoding::v4;
        if (auto lease = lock_source(folder, id, storage, offline_copy)) {
            leases.push_back(std::move(*lease));
        }
    }
    const bool direct = eager || candidate;
    std::optional<Spool> spool;
    if (!direct) {
        auto parent = folders.open(files::FolderPath::from_native(destination.parent_path()));
        spool.emplace(parent.with_temporary_file(files::FileName::from_native("upgrade-scratch"),
                          [](files::DiskFile &file) { return std::move(file); }),
                      options.replay_decode_limits);
    }
    std::vector<DatabaseHistory> input;
    const auto read_input = [&](catalog::DatabaseId id, files::DiskFolder *out) {
        try {
            if (out) {
                input.push_back({candidate ? stage_six(folder, *out, discovery, id, options)
                                           : stage_four(folder, *out, discovery, id, options), {}});
            } else {
                input.push_back(read_database(folder, discovery, id, options, spool.value()));
            }
        } catch (const shared::JournalDecodeRefused &error) {
            const auto option = shared::decode_budget_option(error.budget().budget());
            const auto retry = option.empty()
                ? shared::decode_budget_recovery_advice(error.budget().budget())
                : "Retry with --" + std::string(option) + " N and use the same limit when opening "
                  "the upgraded catalog for recovery.";
            throw UpgradeStopped(
                "A " + std::string(error.in_commit() ? "commit" : "record") + " exceeds the " +
                shared::decode_budget_name(error.budget()) + " in database " + id.uuid().text() +
                ", transaction " + error.transaction().text() +
                ". The source is unchanged and no destination was published. " + retry);
        } catch (const journal::JournalLimit &error) {
            auto detail = std::string(error.what()) + " in database " + id.uuid().text() +
                          ". No destination was published.";
            if (error.fault() == journal::LimitFault::pending_transactions) {
                detail += " Retry with a higher --max-pending-transactions limit.";
            } else if (error.fault() == journal::LimitFault::pending_records) {
                detail += " Retry with a higher --max-pending-record-bytes limit.";
            }
            throw UpgradeStopped(detail);
        }
    };
    if (!direct) {
        for (const auto id : ids) {
            read_input(id, nullptr);
        }
    }
    if (!direct && databases(discovery, stem) != ids) {
        throw std::runtime_error("The source database inventory changed. Retry with a closed catalog.");
    }
    if (!fs::create_directory(destination)) {
        throw std::runtime_error("Destination already exists. Choose a new catalog path.");
    }
    const auto staging = destination / ".journal-upgrade";
    constexpr auto directory_policy = files::DirectoryCreationPolicy::best_effort_all_filesystems;
    {
        auto out = folders.prepare(files::FolderPath::from_native(staging), directory_policy);
        if (direct) {
            for (const auto id : ids) {
                read_input(id, &out.folder);
            }
            if (databases(discovery, stem) != ids) {
                throw std::runtime_error("The source database inventory changed. Retry with a closed catalog.");
            }
        }
        for (const auto &entry : input) {
            for (const auto &[unit, history] : entry.histories) {
                (void)unit;
                if (entry.database.encoding != SourceEncoding::current) {
                    write_history(out.folder, history, entry.database.stem,
                                  options.journal_pending_limits, entry.histories);
                } else {
                    copy_journal(folder, out.folder, history.file);
                }
            }
        }
        if (out.finish_best_effort) {
            out.finish_best_effort();
        }
    }
    const auto published = destination / ".gyldan";
    fs::rename(staging, published);
    try {
        // prepare() makes the new directory entry durable on supported
        // filesystems even when the named directory already exists.
        auto ready = folders.prepare(files::FolderPath::from_native(published), directory_policy);
        if (ready.finish_best_effort) {
            ready.finish_best_effort();
        }
    } catch (...) {
        std::throw_with_nested(std::runtime_error(
            "Converted journals are visible, but the final directory flush failed. "
            "Check the destination before retrying."));
    }
    std::vector<ConvertedDatabase> converted;
    for (auto &entry : input) {
        converted.push_back(std::move(entry.database));
    }
    return converted;
}

void write_hex(std::string_view value) {
    constexpr std::string_view digits = "0123456789abcdef";
    for (const auto byte : value) {
        const auto index = static_cast<unsigned char>(byte);
        std::cout << digits[index >> 4] << digits[index & 15];
    }
}

std::u8string decode(std::string_view hex) {
    if (hex.size() % 2 != 0) {
        throw std::invalid_argument("Invalid path passed to journal converter.");
    }
    std::u8string result;
    result.reserve(hex.size() / 2);
    for (std::size_t i = 0; i != hex.size(); i += 2) {
        const auto first = hex.data() + i;
        const auto last = first + 2;
        unsigned value{};
        const auto [end, error] = std::from_chars(first, last, value, 16);
        if (error != std::errc{} || end != last) {
            throw std::invalid_argument("Invalid path passed to journal converter.");
        }
        result.push_back(static_cast<char8_t>(value));
    }
    return result;
}

template <class UInt = std::uint64_t>
UInt positive_number(std::string_view input, std::string_view option) {
    UInt count{};
    const auto [end, error] = std::from_chars(input.data(), input.data() + input.size(), count);
    if (error != std::errc{} || end != input.data() + input.size() || !count) {
        throw std::invalid_argument(std::string(option) + " must be a positive integer.");
    }
    return count;
}
} // namespace

int main(int argc, const char **argv) {
    const bool candidate = argc >= 13 && std::string_view(argv[argc - 1]) == "--candidate-v6";
    const bool eager = argc >= 13 && std::string_view(argv[argc - 1]) == "--stage-rebuild";
    if (candidate || eager) {
        --argc;
    }
    if (argc != 12 && argc != 13) {
        std::cerr << "Run gyldan-journal-upgrade --help for usage.\n";
        return 2;
    }
    try {
        shared::Options options;
        const std::string_view items = argv[3];
        if (items != "-") {
            options.replay_decode_limits.elements = core::NumericCodec::from_external<core::ElementLimit>(
                positive_number(items, "--max-decode-items"));
        }
        const std::string_view capacity = argv[4];
        if (capacity != "-") {
            options.segment_size = base::ByteCount::bytes(positive_number(capacity, "--segment-size"));
        }
        options.tree_layout = {positive_number(argv[5], "--bplus-node-size"),
                               positive_number(argv[6], "--radix-node-size")};
        const auto offline_copy = std::string_view(argv[7]) == "1";
        const std::string_view pending_transactions = argv[8];
        if (pending_transactions != "-") {
            options.journal_pending_limits.transactions =
                positive_number<std::size_t>(pending_transactions, "--max-pending-transactions");
        }
        const std::string_view pending_record_bytes = argv[9];
        if (pending_record_bytes != "-") {
            options.journal_pending_limits.record_bytes =
                positive_number<std::size_t>(pending_record_bytes, "--max-pending-record-bytes");
        }
        const std::string_view record_bytes = argv[10];
        if (record_bytes != "-") {
            options.replay_decode_limits.record_bytes =
                base::ByteCount::bytes(positive_number(record_bytes, "--max-decode-record-bytes"));
        }
        const std::string_view string_bytes = argv[11];
        if (string_bytes != "-") {
            options.replay_decode_limits.string_bytes =
                base::ByteCount::bytes(positive_number(string_bytes, "--max-decode-string-bytes"));
        }
        const auto name = argc == 13 ? decode(argv[12]) : std::u8string{};
        const auto stem = argc == 13
            ? std::optional(catalog::DatabaseStem::from_text(
                  std::string_view(reinterpret_cast<const char *>(name.data()), name.size())))
            : std::nullopt;
        const auto converted = upgrade(fs::path(decode(argv[1])), fs::path(decode(argv[2])), stem,
                                       options, offline_copy, eager, candidate);
        for (const auto &database : converted) {
            std::cout << static_cast<unsigned>(database.encoding) << '\t';
            write_hex(database.stem.text());
            std::cout << '\t';
            if (database.root_label) {
                write_hex(*database.root_label);
            }
            std::cout << '\n';
        }
    } catch (const UpgradeStopped &error) {
        std::cerr << "Journal upgrade stopped: " << error.what() << '\n';
        return 1;
    } catch (const base::Damaged &error) {
        std::cerr << "Damaged source journal: " << error.what() << '\n';
        return 1;
    } catch (const journal::JournalDamaged &error) {
        std::cerr << "Damaged source journal: " << error.what() << '\n';
        return 1;
    } catch (const core::ValueError &error) {
        if (error.reason() == core::ValueFault::invalid_segment_size) {
            std::cerr << "Journal upgrade stopped: --segment-size must be a supported multiple "
                         "of 65,536 bytes.\n";
        } else if (error.reason() == core::ValueFault::invalid_tree_layout) {
            std::cerr << "Journal upgrade stopped: the B+ and radix node sizes must be at least "
                         "2 and fit the configured segment size.\n";
        } else {
            std::cerr << "Journal upgrade failed: " << error.what() << '\n';
        }
        return 1;
    } catch (const shared::DatabaseRefused &error) {
        switch (error.reason()) {
        case shared::Refusal::journal_damaged:
        case shared::Refusal::journal_invalid:
            std::cerr << "Damaged source journal.\n";
            break;
        case shared::Refusal::unsupported_format:
            std::cerr << "Unrecognized source journal format.\n";
            break;
        case shared::Refusal::busy:
            std::cerr << "Source catalog is in use. Close it before upgrading.\n";
            break;
        case shared::Refusal::journal_missing:
            std::cerr << "The source journal set is missing a committed child journal.\n";
            break;
        default:
            std::cerr << "Cannot select the source journal set. Check the catalog and "
                         "the --database selector.\n";
            break;
        }
        return 1;
    } catch (const std::exception &error) {
        std::cerr << "Journal upgrade failed: " << error.what() << '\n';
        return 1;
    }
}
