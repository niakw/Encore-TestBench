// GPL-3.0-or-later. Executes shipping Maxwell3D::ProcessCBMultiData.
// GPU memory/page-table are mocked only at their external write boundary.
#include <algorithm>
#include <array>
#include <cassert>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>

using u32=std::uint32_t;
using GPUVAddr=std::uint64_t;
#define ASSERT(condition) assert(condition)

namespace Tegra::Engines {
struct Maxwell3D {
    struct Buffer {
        GPUVAddr base{0x1000};
        u32 offset{};
        u32 size{};
        GPUVAddr Address() const { return base; }
    };
    struct Registers { Buffer const_buffer{}; } regs{};
    struct MemoryManager {
        std::array<std::uint8_t,96> bytes{};
        GPUVAddr base{0x1000};
        size_t declared_size{};
        size_t writes{};
        size_t last_written{};
        void WriteBlockCached(GPUVAddr address,const u32* data,size_t count) {
            assert(data);
            assert(address >= base);
            const size_t offset=static_cast<size_t>(address-base);
            assert(offset <= declared_size);
            assert(count <= declared_size-offset);
            assert(offset + count <= bytes.size());
            assert((count % sizeof(u32)) == 0);
            std::memcpy(bytes.data()+offset,data,count);
            ++writes;
            last_written=count;
        }
    } memory_manager{};
    void ProcessCBMultiData(const u32* start_base,u32 amount);
};
__PRODUCTION_MAXWELL_CBUF_METHOD__
}

using Tegra::Engines::Maxwell3D;
static void Set(Maxwell3D& engine,u32 size,u32 offset) {
    engine.regs.const_buffer.size=size;
    engine.regs.const_buffer.offset=offset;
    engine.memory_manager.declared_size=size;
}
static u32 Read(const Maxwell3D& engine, size_t byte_offset) {
    u32 value{};
    std::memcpy(&value,engine.memory_manager.bytes.data()+byte_offset,sizeof(value));
    return value;
}
int main() {
    constexpr u32 words[]={0x11223344,0x55667788,0x99aabbcc};
    {
        Maxwell3D gpu;
        Set(gpu,16,0);
        gpu.ProcessCBMultiData(words,2);
        assert(gpu.memory_manager.writes==1 && gpu.memory_manager.last_written==8);
        assert(gpu.regs.const_buffer.offset==8);
        assert(Read(gpu,0)==words[0] && Read(gpu,4)==words[1]);
        assert(Read(gpu,8)==0);
    }
    {
        // Host write stops at the guest CBUF limit; the submitted cursor
        // advances across the dropped tail (upstream hardware semantics).
        Maxwell3D gpu;
        Set(gpu,16,8);
        gpu.ProcessCBMultiData(words,3);
        assert(gpu.memory_manager.last_written==8 && gpu.memory_manager.writes==1);
        assert(gpu.regs.const_buffer.offset==20);
        assert(Read(gpu,8)==words[0] && Read(gpu,12)==words[1]);
        assert(Read(gpu,16)==0);
        gpu.ProcessCBMultiData(words,1);
        assert(gpu.memory_manager.writes==1 && gpu.regs.const_buffer.offset==24);
    }
    {
        // Never write a partial trailing 32-bit word.
        Maxwell3D gpu;
        Set(gpu,18,12);
        gpu.ProcessCBMultiData(words,3);
        assert(gpu.memory_manager.writes==1 && gpu.memory_manager.last_written==4);
        assert(gpu.regs.const_buffer.offset==24);
        assert(Read(gpu,12)==words[0] && Read(gpu,16)==0);
    }
    {
        Maxwell3D gpu;
        Set(gpu,15,12);
        gpu.ProcessCBMultiData(words,2);
        assert(gpu.memory_manager.writes==0 && gpu.regs.const_buffer.offset==20);
    }
    {
        Maxwell3D gpu;
        Set(gpu,16,18);
        gpu.ProcessCBMultiData(words,2);
        assert(gpu.memory_manager.writes==0 && gpu.regs.const_buffer.offset==26);
    }
    {
        Maxwell3D gpu;
        Set(gpu,0,0);
        gpu.ProcessCBMultiData(words,1);
        assert(gpu.memory_manager.writes==0 && gpu.regs.const_buffer.offset==4);
    }
    {
        Maxwell3D gpu;
        Set(gpu,16,8);
        gpu.ProcessCBMultiData(words,0);
        assert(gpu.memory_manager.writes==0 && gpu.regs.const_buffer.offset==8);
    }
    std::puts("MAXWELL_REAL_CBUF_BOUNDS_PASS full_word=1 tail_drop=1 cursor=1 "
              "unaligned_end=1 offset_past_end=1 zero_size=1 zero_amount=1");
}
