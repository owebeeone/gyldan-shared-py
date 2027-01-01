#pragma once

#include <algorithm>
#include <array>
#include <cstdint>
#include <gyldan/base/crc32c.h>
#include <gyldan/shared/native_replay.h>

namespace journal_upgrade {
namespace base = gyldan::base;
namespace core = gyldan::core;

// Private to a single invocation. Only the trusted, in-process ticket supplies
// offsets, maximum document length and checksum. No scratch recovery protocol.
template <class File> class UpgradeSpool {
    using Offset = base::ByteOffset;
    using Count = base::ByteCount;
    File file_;
    Offset end_ = Offset::zero();
    core::DecodeLimits limits_;
    static constexpr std::size_t window = 65536;

  public:
    struct Ticket {
        Offset start;
        Offset end;
        std::size_t largest;
        base::Checksum32 checksum;
    };

    explicit UpgradeSpool(File file, core::DecodeLimits limits)
        : file_(std::move(file)), limits_(limits) {}

    template <class Emit> Ticket store(Emit emit) {
        const auto start = end_;
        base::Crc32c crc;
        std::size_t largest = 0;
        base::Bytes block;
        block.reserve(window);
        auto flush = [&] {
            if (block.empty()) {
                return;
            }
            const auto next = end_ + Count::bytes(block.size());
            file_.append(block);
            end_ = next;
            block.clear();
        };
        auto append = [&](base::ByteView bytes) {
            crc.add(bytes);
            while (!bytes.empty()) {
                const auto n = std::min(bytes.size(), window - block.size());
                base::append(block, bytes.first(n));
                bytes = bytes.subspan(n);
                if (block.size() == window) {
                    flush();
                }
            }
        };
        emit([&](base::ByteView document) {
            largest = std::max(largest, document.size());
            std::array<std::uint8_t, 8> length{};
            auto n = static_cast<std::uint64_t>(document.size());
            for (auto it = length.rbegin(); it != length.rend(); ++it) {
                *it = static_cast<std::uint8_t>(n);
                n >>= 8;
            }
            append(length);
            append(document);
        });
        flush();
        if (Offset::zero() + file_.length() != end_) {
            throw std::runtime_error("Short upgrade scratch write");
        }
        return {start, end_, largest, crc.value()};
    }

    template <class Consume> void load(const Ticket &ticket, Consume consume) {
        auto offset = ticket.start;
        base::Bytes block;
        base::ByteView pending;
        base::Crc32c crc;
        auto read = [&](std::size_t count) {
            if (count > base::NumberAccess::raw(distance(offset, ticket.end)) + pending.size()) {
                throw std::runtime_error("Truncated upgrade scratch document");
            }
            base::Bytes bytes;
            bytes.reserve(count);
            while (bytes.size() < count) {
                if (pending.empty()) {
                    const auto n = std::min(Count::bytes(window), distance(offset, ticket.end));
                    block = file_.read(offset, n);
                    if (block.size() != base::NumberAccess::raw(n)) {
                        throw std::runtime_error("Short upgrade scratch read");
                    }
                    offset = offset + n;
                    crc.add(block);
                    pending = block;
                }
                const auto n = std::min(count - bytes.size(), pending.size());
                base::append(bytes, pending.first(n));
                pending = pending.subspan(n);
            }
            return bytes;
        };
        while (offset != ticket.end || !pending.empty()) {
            std::uint64_t n = 0;
            for (auto byte : read(8)) {
                n = (n << 8) | byte;
            }
            if (!n || n > ticket.largest) {
                throw std::runtime_error("Invalid upgrade scratch length");
            }
            consume(read(static_cast<std::size_t>(n)), limits_);
        }
        if (crc.value() != ticket.checksum) {
            throw std::runtime_error("Upgrade scratch checksum mismatch");
        }
    }
};

} // namespace journal_upgrade
