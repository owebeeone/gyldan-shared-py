#include "../native/upgrade_spool.h"
#include <memory>
#include <stdexcept>

namespace {
using namespace gyldan;

struct File {
    std::shared_ptr<base::Bytes> bytes;
    bool short_write = false;

    void append(base::ByteView part) {
        if (part.size() > 65536) {
            throw std::logic_error("unbounded write");
        }
        base::append(*bytes, part.first(part.size() - unsigned(short_write)));
    }

    base::ByteCount length() const { return base::ByteCount::bytes(bytes->size()); }

    base::Bytes read(base::ByteOffset at, base::ByteCount count) const {
        auto n = base::NumberAccess::raw(count);
        if (n > 65536) {
            throw std::logic_error("unbounded read");
        }
        const auto offset = base::NumberAccess::raw(at);
        if (offset >= bytes->size()) {
            return {};
        }
        const auto view = base::ByteView(*bytes).subspan(offset);
        return {view.begin(), view.begin() + std::min<std::size_t>(n, view.size())};
    }
};

template <class Run> void refused(Run run) {
    try {
        run();
    } catch (const std::runtime_error &) {
        return;
    }
    throw std::logic_error("scratch damage accepted");
}
} // namespace

int main() {
    using Spool = journal_upgrade::UpgradeSpool<File>;
    const auto bytes = std::make_shared<base::Bytes>();
    Spool spool(File{bytes}, {});
    const base::Bytes a(65525, 17), b(131077, 23);
    const auto first = spool.store([&](auto put) { put(a); put(b); });
    const auto second = spool.store([&](auto put) { put(b); });
    auto verify = [&] {
        int seen = 0;
        spool.load(first, [&](const auto &doc, const auto &) {
            if (doc != (seen++ ? b : a)) {
                throw std::logic_error("wrong document");
            }
        });
        if (seen != 2) {
            throw std::logic_error("missing document");
        }
    };
    verify();
    const auto discard = [](const auto &, const auto &) {};
    (*bytes)[0] = 255;
    refused([&] { spool.load(first, discard); });
    (*bytes)[0] = 0;
    (*bytes)[32] ^= 1;
    refused([&] { spool.load(first, discard); });
    (*bytes)[32] ^= 1;
    bytes->pop_back();
    refused([&] { spool.load(second, discard); });
    verify();
    Spool broken(File{std::make_shared<base::Bytes>(), true}, {});
    refused([&] { broken.store([&](auto put) { put(a); }); });
}
