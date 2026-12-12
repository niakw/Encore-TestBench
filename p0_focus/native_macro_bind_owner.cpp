// GPL-3.0-or-later. Executes shipping Maxwell3D::ProcessMacroBind.
#include <array>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <limits>
using u32=std::uint32_t;

namespace Tegra::Engines {
struct Maxwell3D {
    struct {
        struct { u32 start_address_ptr{}; } load_mme{};
    } regs{};
    std::array<u32,0x80> macro_positions{};
    void ProcessMacroBind(u32 data);
};
__PRODUCTION_MAXWELL_MACRO_BIND__
}
using Tegra::Engines::Maxwell3D;

int main() {
    Maxwell3D gpu;
    gpu.ProcessMacroBind(0x1234);
    assert(gpu.macro_positions[0] == 0x1234 &&
           gpu.regs.load_mme.start_address_ptr == 1);
    gpu.regs.load_mme.start_address_ptr = 0x7f;
    gpu.ProcessMacroBind(0x5678);
    assert(gpu.macro_positions[0x7f] == 0x5678 &&
           gpu.regs.load_mme.start_address_ptr == 0x80);

    // Rejected high index never overwrites an earlier macro entry.
    const auto before = gpu.macro_positions;
    gpu.ProcessMacroBind(0xdeadbeef);
    assert(gpu.macro_positions == before &&
           gpu.regs.load_mme.start_address_ptr == 0x81);
    gpu.regs.load_mme.start_address_ptr = 0xffffffffU;
    gpu.ProcessMacroBind(0xfeedcafe);
    assert(gpu.macro_positions == before &&
           gpu.regs.load_mme.start_address_ptr == 0);
    // u32 guest-visible cursor still wraps; 0 becomes valid again.
    gpu.ProcessMacroBind(0xcafef00d);
    assert(gpu.macro_positions[0] == 0xcafef00d &&
           gpu.macro_positions[0x7f] == 0x5678 &&
           gpu.regs.load_mme.start_address_ptr == 1);
    std::puts("MAXWELL_REAL_MACRO_BIND_BOUNDS_PASS in_range=1 high_drop=1 cursor=1 wrap=1");
}
