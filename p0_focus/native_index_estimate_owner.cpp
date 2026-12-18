// GPL-3.0-or-later: compile unmodified Maxwell3D::GetIndexBufferByteSize
// AND EstimateIndexBufferSize from the shipping Encore vendor. The C797
// class-specific 40-bit byte count must not be mistaken for an NS1 end VA.
// Only host GMMU mapping and vertex-count inputs are simulated.
#include <algorithm>
#include <array>
#include <cassert>
#include <climits>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <limits>
using std::size_t;
using u32 = std::uint32_t;
using u64 = std::uint64_t;
using GPUVAddr = std::uint64_t;

namespace Tegra::Engines { struct Maxwell3D; }
namespace Service::Nvidia::Devices {
struct NativeGpuChannelRegistry {
    bool native{};
    static NativeGpuChannelRegistry& Instance() {
        static NativeGpuChannelRegistry registry;
        return registry;
    }
    bool CaptureGraphicsTicket(const Tegra::Engines::Maxwell3D*) const {
        return native;
    }
};
}
namespace Tegra::Engines {
struct Maxwell3D {
    struct Regs {
        struct IndexBuffer {
            GPUVAddr begin{0x1000}, limit{0x1000};
            size_t width{4};
            GPUVAddr StartAddress() const { return begin; }
            GPUVAddr EndAddress() const { return limit; }
            size_t FormatSizeInBytes() const { return width; }
        };
        std::array<u32, 256> reg_array{};
        IndexBuffer index_buffer{};
    } regs;
    struct MemoryManager {
        size_t mapped_bytes{4096};
        size_t GetMemoryLayoutSize(GPUVAddr start, size_t requested) const {
            assert(start == 0x1000);
            return std::min(mapped_bytes, requested);
        }
    } memory_manager;
    u32 vertices{};
    u32 GetMaxCurrentVertices() { return vertices; }
__PRODUCTION_NATIVE_INDEX_SIZE_ABI__
    u64 GetIndexBufferByteSize(const Regs::IndexBuffer& index_buffer) const;
    size_t EstimateIndexBufferSize();
};
__PRODUCTION_MAXWELL_INDEX_BYTE_SIZE_AND_ESTIMATE_METHODS__
}
int main() {
    using Tegra::Engines::Maxwell3D;
    auto& registry = Service::Nvidia::Devices::NativeGpuChannelRegistry::Instance();
    registry.native = false;
    const auto check = [](size_t width, u64 span, u32 vertices,
                          size_t mapped, size_t expected) {
        Maxwell3D engine;
        engine.regs.index_buffer.width = width;
        engine.regs.index_buffer.limit = 0x1000 + span;
        engine.vertices = vertices;
        engine.memory_manager.mapped_bytes = mapped;
        assert(engine.EstimateIndexBufferSize() == expected);
    };
    // Indexed vertex pulling: no classic enabled streams, but indices
    // still drive the draw. Test the actual NS1 legacy end VA in INDEX units.
    check(4, 64, 0, 64, 16);
    check(2, 20, 0, 20, 10);
    check(1, 7, 0, 7, 7);
    check(4, 64, 2, 64, 8);
    check(4, 4, 100, 4096, 1);
    check(4, 3, 100, 4096, 0);
    check(2, 8, 100, 6, 3);
    check(1, 3, 100, 4096, 3);
    check(4, 0, 0, 4096, 0);
    Maxwell3D reversed;
    reversed.regs.index_buffer.begin = 0x2000;
    reversed.regs.index_buffer.limit = 0x1000;
    assert(reversed.EstimateIndexBufferSize() == 0);

    // Native C797 index data is a 40-bit BYTE SIZE, not the Maxwell limit.
    // Leave the legacy limit stale, proving we exercise the new data owner.
    registry.native = true;
    const auto check_native = [](u32 high, u32 low, u32 vertices,
                                 size_t mapped, size_t expected) {
        Maxwell3D engine;
        engine.regs.index_buffer.limit = 0x1000; // would yield 0 on NS1
        engine.regs.reg_array[Maxwell3D::NativeIndexSizeMethodBase] = high;
        engine.regs.reg_array[Maxwell3D::NativeIndexSizeMethodBase + 1] = low;
        engine.vertices = vertices;
        engine.memory_manager.mapped_bytes = mapped;
        assert(engine.EstimateIndexBufferSize() == expected);
    };
    check_native(0, 64, 0, 64, 16);
    check_native(0, 64, 2, 64, 8);
    check_native(0, 0, 0, 64, 0);
    check_native(1, 0, 0, 64, 16); // high 40-bit size word
    check_native(0x100, 64, 0, 64, 16); // only high's low 8 bits
    Maxwell3D overflow;
    overflow.regs.index_buffer.begin = std::numeric_limits<GPUVAddr>::max() - 3;
    overflow.regs.reg_array[Maxwell3D::NativeIndexSizeMethodBase + 1] = 8;
    assert(overflow.EstimateIndexBufferSize() == 0);
    registry.native = false;
    std::puts("P1_MAXWELL_INDEX_ESTIMATE_PASS native_40bit=1 "
              "ns1_end_address=1 vertex_pulling=1 byte_unit=1 "
              "mapping_cap=1 vertex_cap=1 reversed_range=1 overflow=1");
}
