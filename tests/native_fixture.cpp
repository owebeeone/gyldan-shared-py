#include <filesystem>
#include <iostream>
#include <string>
#include <gyldan/shared/unit_files.h>
#include <gyldan/mapped/segment_files.h>
#include <gyldan/shared/discovery.h>
#include <gyldan/shared/authority.h>

namespace s = gyldan::shared;
namespace f = gyldan::files;

std::filesystem::path decoded(std::string_view hex) {
    std::u8string value;
    if (hex.size() % 2 != 0) {
        throw std::invalid_argument("odd fixture path");
    }
    for (std::size_t i = 0; i < hex.size(); i += 2) {
        value.push_back(
            static_cast<char8_t>(std::stoul(std::string(hex.substr(i, 2)), nullptr, 16)));
    }
    return std::filesystem::path(value);
}

int main(int argc, char **argv) {
    try {
        if (argc < 3) {
            return 2;
        }
        const auto root = decoded(argv[2]);
        const auto path = root / ".gyldan";
        f::DiskFolders folders;
        if (std::string_view(argv[1]) == "clean") {
            if (!std::filesystem::equivalent(root.parent_path(),
                                             std::filesystem::temp_directory_path()) ||
                !root.filename().native().starts_with(
                    f::detail::native_ascii("gyldan-shared-py-"))) {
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
