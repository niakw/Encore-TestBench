// GPL-3.0-or-later: compile unmodified Maxwell3D::EstimateIndexBufferSize
// extracted from the shipping Encore vendor, with a bounded host memory owner.
// This exercises the actual indirect-index-count calculation, not a copied formula.
#include <algorithm>
#include <cassert>
#include <climits>
#include <cstddef>
#include <cstdint>
#include <cstdio>
using std::size_t;
using u32 = std::uint32_t;
using u64 = std::uint64_t;
using GPUVAddr = std::uint64_t;
namespace Tegra::Engines {
struct Maxwell3D {
    struct IndexBuffer {
        GPUVAddr begin{0x1000}, limit{0x1000};
        size_t width{4};
        GPUVAddr StartAddress() const { return begin; }
        GPUVAddr EndAddress() const { return limit; }
        size_t FormatSizeInBytes() const { return width; }
    };
    struct {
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
    size_t EstimateIndexBufferSize();
};
__PRODUCTION_MAXWELL_INDEX_ESTIMATE_METHOD__
}
int main() {
    using Tegra::Engines::Maxwell3D;
    const auto check = [](size_t width, u64 span, u32 vertices,
                          size_t mapped, size_t expected) {
        Maxwell3D engine;
        engine.regs.index_buffer.width = width;
        engine.regs.index_buffer.limit = 0x1000 + span;
        engine.vertices = vertices;
        engine.memory_manager.mapped_bytes = mapped;
        assert(engine.EstimateIndexBufferSize() == expected);
    };
    // Indexed vertex pulling: no classic enabled vertex streams, but
    // real indices still drive a draw. Previous Encore returned zero.
    check(4, 64, 0, 64, 16);
    check(2, 20, 0, 20, 10);
    check(1, 7, 0, 7, 7);
    // The limit, memory layout and vertex cap must all use INDEX units.
    check(4, 64, 2, 64, 8);
    check(4, 4, 100, 4096, 1);
    check(4, 3, 100, 4096, 0);
    check(2, 8, 100, 6, 3);
    check(1, 3, 100, 4096, 3);
    check(4, 0, 0, 4096, 0);
    // Reversed guest index address limits never underflow.
    Maxwell3D reversed;
    reversed.regs.index_buffer.begin = 0x2000;
    reversed.regs.index_buffer.limit = 0x1000;
    assert(reversed.EstimateIndexBufferSize() == 0);
    std::puts("P1_MAXWELL_INDEX_ESTIMATE_PASS vertex_pulling=1 byte_unit=1 "
              "mapping_cap=1 vertex_cap=1 reversed_range=1");
}
