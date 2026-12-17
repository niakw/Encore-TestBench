// GPL-3.0-or-later: compile unmodified Puller::CallNative3D from shipping C++.
// Only GPU submission, memory mapping and register shell are host fakes.
#include <algorithm>
#include <array>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <memory>
#include <span>
#include <stdexcept>
#include <string_view>
#include <vector>
#include "video_core/native_ampere_macro_state.h"
#include "video_core/native_combined_draw.h"
using u32=std::uint32_t;
using u64=std::uint64_t;
using GPUVAddr=std::uint64_t;
#define LOG_ERROR(...) ((void)0)
#define UNIMPLEMENTED_MSG(...) ((void)0)

namespace Tegra::Engines {
struct Maxwell3D {
    struct Regs {
        static constexpr std::size_t NUM_REGS=0xe00;
        enum class PrimitiveTopology : u32 { Triangles=3 };
        enum class ShadowRamControl : u32 { Track=0, TrackWithFilter=1, Passthrough=2, Replay=3 };
        ShadowRamControl shadow_ram_control{};
        std::array<u32,NUM_REGS> reg_array{};
        u32 global_base_vertex_index{};
        u32 global_base_instance_index{};
        static constexpr u32 RegisterOf(std::string_view name) {
            // These are host-only fixture selectors, NOT Maxwell ABI validation.
            return name=="load_mme.instruction_ptr" ? 0x45 :
                   name=="load_mme.instruction" ? 0x46 :
                   name=="load_mme.start_address_ptr" ? 0x47 :
                   name=="load_mme.start_address" ? 0x48 :
                   name=="shadow_ram_control" ? 0x49 :
                   name=="const_buffer.size" ? 0x170 :
                   name=="const_buffer.address_high" ? 0x171 :
                   name=="const_buffer.address_low" ? 0x172 :
                   name=="const_buffer.offset" ? 0x173 :
                   name=="const_buffer.buffer" ? 0x180 : 0xffffffffu;
        }
    } regs{}, shadow_state{};
    struct DrawManager {
        enum class DrawMode { General };
        struct DrawState {
            DrawMode draw_mode{DrawMode::General};
            u32 instance_count{};
            bool draw_indexed{};
        } draw_state{};
        unsigned draws{}, indexed_draws{}, deferred{};
        u32 last_first{}, last_count{};
        void DrawDeferred(Maxwell3D&) {++deferred;}
        void DrawIndex(Maxwell3D&, Regs::PrimitiveTopology, u32 first,
                       u32 count, u32, u32, u32) {
            ++draws;++indexed_draws;last_first=first;last_count=count;
        }
        void DrawArray(Maxwell3D&, Regs::PrimitiveTopology, u32 first,
                       u32 count, u32, u32) {
            ++draws;last_first=first;last_count=count;
        }
    } draw_manager{};
    // Only the fixture's guest-memory shell is fake. Puller::CallNative3D,
    // the TU104 executor, staging and CBUF read overlay are production C++.
    std::array<u32,4096>* cbuf_words{};
    void CallMethod(int&, u32 address, u32 value, bool) {
        if (address>=Regs::NUM_REGS) throw std::runtime_error("register overflow");
        const auto mode=shadow_state.shadow_ram_control;
        u32 applied=value;
        if (mode==Regs::ShadowRamControl::Track ||
            mode==Regs::ShadowRamControl::TrackWithFilter)
            shadow_state.reg_array[address]=value;
        else if (mode==Regs::ShadowRamControl::Replay)
            applied=shadow_state.reg_array[address];
        regs.reg_array[address]=applied;
        if (address>=0x180 && address<0x190) {
            // Mirror Maxwell3D::ProcessCBData's memory write and cursor
            // side effects in the fixture; real CallNative3D delays this
            // method until the whole guest macro has validated.
            const u32 offset=regs.reg_array[0x173];
            const u32 size=regs.reg_array[0x170];
            const GPUVAddr base=(GPUVAddr{regs.reg_array[0x171]}<<32) |
                                regs.reg_array[0x172];
            if (cbuf_words && base==0x1000 && offset<=size &&
                size-offset>=4 && offset<=cbuf_words->size()*sizeof(u32)-4) {
                std::memcpy(reinterpret_cast<unsigned char*>(cbuf_words->data())+offset,
                            &applied,sizeof(applied));
            }
            regs.reg_array[0x173]=offset+4;
        }
        if (address==0x49)
            shadow_state.shadow_ram_control=
                static_cast<Regs::ShadowRamControl>(value);
    }
    void ConsumeSink(int&) {}
};
}
#define MAXWELL3D_REG_INDEX(field) Tegra::Engines::Maxwell3D::Regs::RegisterOf(#field)

namespace VideoCommon {
enum class CacheType { QueryCache };
}
namespace Tegra {
struct Payload { Engines::Maxwell3D maxwell_3d{}; };
struct ChannelState { Payload* payload{}; bool native=true; };
struct FakeGpuMemory {
    bool mapped=true;
    std::array<u32,4096> words{101,202,303,404};
    std::size_t mapped_words{4};
    bool IsFullyMappedRange(GPUVAddr address,std::size_t bytes) const {
        const auto mapped_bytes=mapped_words*sizeof(u32);
        return mapped && address>=0x1000 &&
            address-0x1000<=mapped_bytes &&
            bytes<=mapped_bytes-(address-0x1000);
    }
    void ReadBlock(GPUVAddr address,void* output,std::size_t bytes) const {
        if (!IsFullyMappedRange(address,bytes))
            throw std::runtime_error("unexpected unmapped guest read");
        const auto* src=reinterpret_cast<const unsigned char*>(words.data());
        std::memcpy(output,src+(address-0x1000),bytes);
    }
    bool IsMemoryDirty(GPUVAddr,std::size_t,VideoCommon::CacheType) const {
        // This fixture's CBUF span contains no pending query report;
        // the production Puller still executes its query-dirty predicate.
        return false;
    }
    void FlushRegion(GPUVAddr,std::size_t,VideoCommon::CacheType) {
        throw std::runtime_error("unexpected query cache flush in CBUF fixture");
    }
};
struct FakeRasterizer {
    void ReleaseFences(bool) {
        throw std::runtime_error("unexpected dirty query fence in CBUF fixture");
    }
};
struct FakeRenderer {
    FakeRasterizer rasterizer;
    FakeRasterizer* ReadRasterizer(){return &rasterizer;}
};
struct FakeGpu {
    FakeRenderer renderer;
    FakeRenderer& Renderer(){return renderer;}
};
struct FakeSystem {
    int legacy{};
    FakeGpu gpu;
    operator int&(){return legacy;}
    FakeGpu& GPU(){return gpu;}
};
struct DmaPusher {
    ChannelState channel_state{};
    FakeSystem system{};
    FakeGpuMemory memory_manager{};
    [[noreturn]] void FailNativeSubmission(const char* reason) {
        throw std::runtime_error(reason);
    }
};
}
namespace Service::Nvidia::Devices {
struct NativeGpuChannelRegistry {
    static NativeGpuChannelRegistry& Instance() {
        static NativeGpuChannelRegistry registry;
        return registry;
    }
    bool IsNative(const Tegra::ChannelState* channel) const {
        return channel && channel->native;
    }
};
}
namespace Tegra::Engines {
class Puller {
public:
    Tegra::NativeAmpereMacroState::DataRam native_mme_dram{};
    std::unique_ptr<Tegra::NativeAmpereMacroState> native_3d;
    std::vector<u32> native_parameters;
    u32 native_macro_method{};
    bool native_3d_failed{};
    void CallNative3D(Tegra::DmaPusher&,u32,std::span<const u32>,bool);
};
__PRODUCTION_3D_METHOD__
}
using Tegra::Engines::Puller;
using W=std::uint32_t;
static std::array<W,3> ReadAndEmit(W index,W dest,bool end=true) {
    std::array<W,3> bits{};
    auto field=[&](unsigned start,unsigned width,W value){
        for(unsigned b=0;b<width;++b)if((value>>b)&1u)
            bits[(start+b)/32] |= W{1}<<((start+b)%32);
    };
    field(0,1,end ? 1 : 0);field(10,5,22);field(15,5,0);
    field(20,5,25);field(25,5,24);field(30,16,index);
    field(51,5,24);field(56,5,24);field(61,5,24);
    field(66,16,dest);field(82,3,6);field(85,4,1);
    return {bits[2],bits[1],bits[0]};
}
static std::array<W,3> Noop() {
    std::array<W,3> bits{};
    auto field=[&](unsigned start,unsigned width,W value){
        for(unsigned b=0;b<width;++b)if((value>>b)&1u)
            bits[(start+b)/32] |= W{1}<<((start+b)%32);
    };
    for(unsigned s:{15u,20u,25u,51u,56u,61u})field(s,5,24);
    return {bits[2],bits[1],bits[0]};
}
static std::vector<W> Program(W reg,W dest) {
    std::vector<W> words;
    for(const auto& item:{ReadAndEmit(reg,dest),Noop()})
        words.insert(words.end(),item.begin(),item.end());
    return words;
}
// Encode one real TU104 96-bit instruction. Consume the single GPFIFO
// trigger word first, then append the two guest-memory words to the load FIFO.
// Encode one TU104 instruction consuming one or two guest macro FIFO words,
// without publishing GPU state. Deliberately separate input consumption from
// the later method output so the P0 console signature can be replayed.
static std::array<W,3> ConsumeGuestParameters(bool two) {
    std::array<W,3> bits{};
    auto field=[&](unsigned start,unsigned width,W value){
        for(unsigned b=0;b<width;++b)if((value>>b)&1u)
            bits[(start+b)/32] |= W{1}<<((start+b)%32);
    };
    field(15,5,24); field(20,5,28); field(25,5,24);
    field(51,5,24); field(56,5,two ? 29 : 24); field(61,5,24);
    return {bits[2],bits[1],bits[0]};
}
static std::array<W,3> FifoedDmaRequest(W count) {
    std::array<W,3> bits{};
    auto field=[&](unsigned start,unsigned width,W value){
        for(unsigned b=0;b<width;++b)if((value>>b)&1u)
            bits[(start+b)/32] |= W{1}<<((start+b)%32);
    };
    field(15,5,24);field(20,5,24);field(25,5,24);
    field(30,16,count);
    field(51,5,24);field(56,5,28);field(61,5,24);
    field(66,16,0x158);field(82,3,6);field(85,4,5);
    return {bits[2],bits[1],bits[0]};
}
static std::array<W,3> FifoToRegister(W dst,bool end) {
    std::array<W,3> bits{};
    auto field=[&](unsigned start,unsigned width,W value){
        for(unsigned b=0;b<width;++b)if((value>>b)&1u)
            bits[(start+b)/32] |= W{1}<<((start+b)%32);
    };
    field(0,1,end ? 1 : 0);field(15,5,0);
    field(20,5,28);field(25,5,24);
    field(51,5,24);field(56,5,24);field(61,5,24);
    field(66,16,dst);field(82,3,6);field(85,4,1);
    return {bits[2],bits[1],bits[0]};
}
static std::vector<W> ProgramReplayDma(bool transition) {
    std::vector<W> words;
    const auto append=[&](const std::array<W,3>& instruction) {
        words.insert(words.end(),instruction.begin(),instruction.end());
    };
    if (transition) {
        append(ReadAndEmit(0x202,0x155,false)); // Track low GPU address
        append(ReadAndEmit(0x203,0x49,false));  // Enter Replay
    }
    append(ReadAndEmit(0x200,0x155,false));    // Replayed low address, not raw
    append(ReadAndEmit(0x201,0x157,true));     // MME_DMA_READ count
    append(Noop());
    return words;
}
static std::vector<W> ProgramFifoedDma(W count=2) {
    std::vector<W> words;
    for(const auto& item:{FifoedDmaRequest(count),FifoToRegister(0x251,false),
                          FifoToRegister(0x252,true),Noop()})
        words.insert(words.end(),item.begin(),item.end());
    return words;
}
static void Send(Puller& p,Tegra::DmaPusher& dma,W method,
                 const std::vector<W>& data,bool last=true) {
    p.CallNative3D(dma,method,data,last);
}
static void Bind(Puller& p,Tegra::DmaPusher& dma,
                 W position,W pc,W register_read,W destination) {
    Send(p,dma,0x45,{pc});
    Send(p,dma,0x46,Program(register_read,destination));
    Send(p,dma,0x47,{position});
    Send(p,dma,0x48,{pc});
}
int main() {
    Tegra::Payload payload;
    Tegra::DmaPusher dma;
    dma.channel_state.payload=&payload;
    Puller p;
    p.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(&p.native_mme_dram);
    auto& engine=payload.maxwell_3d;
    // Lichii/Eglantine: invalid TU104 code pointers saturate the upload
    // cursor. Subsequent code words are ignored, never a fatal GPFIFO.
    // Recovery must still upload and execute a valid macro unmodified.
    Puller ignored_code;
    ignored_code.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
        &ignored_code.native_mme_dram);
    Send(ignored_code,dma,0x45,{0x2aab});
    Send(ignored_code,dma,0x46,{0xdeadbeef,0xfeedface});
    Send(ignored_code,dma,0x45,{0x55555556}); // Also guards ptr*3 wrap.
    Send(ignored_code,dma,0x46,{0x12345678});
    assert(!ignored_code.native_3d_failed &&
           ignored_code.native_3d->UploadedWords()==0);
    Send(ignored_code,dma,0x200,{0x1234abcd});
    Bind(ignored_code,dma,0,0x1010,0x200,0x268);
    Send(ignored_code,dma,0xe00,{1});
    assert(engine.regs.reg_array[0x268]==0x1234abcd);
    assert(!ignored_code.native_3d_failed);
    // C797: out-of-table bind cursors/unused sentinel entry PCs are
    // accepted as uploads, not misreported as native MME crashes.
    // The guest-visible 3D pointer still advances across ignored binds.
    Send(ignored_code,dma,0x47,{0x80});
    Send(ignored_code,dma,0x48,{0xfeedface,0x123});
    assert(!ignored_code.native_3d_failed && engine.regs.reg_array[0x47]==0x82);
    Send(ignored_code,dma,0x47,{0x7f});
    Send(ignored_code,dma,0x48,{0xffffffff,0x1010});
    assert(!ignored_code.native_3d_failed && engine.regs.reg_array[0x47]==0x81);
    bool invalid_position_executed=false;
    try{Send(ignored_code,dma,0xffe,{1});}
    catch(const std::runtime_error&){invalid_position_executed=true;}
    assert(invalid_position_executed && ignored_code.native_3d_failed);
    // Repeated non-incrementing pointer-method arguments are legal GPFIFO:
    // each word is applied in order and the last cursor selects the upload.
    // These are actual CallNative3D calls extracted from shipping C++.
    Puller repeated_pointers;
    repeated_pointers.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
        &repeated_pointers.native_mme_dram);
    Send(repeated_pointers,dma,0x200,{0xfacecafe});
    Send(repeated_pointers,dma,0x45,{0x2aab,0x1010});
    Send(repeated_pointers,dma,0x46,Program(0x200,0x272));
    Send(repeated_pointers,dma,0x47,{0x80,5});
    Send(repeated_pointers,dma,0x48,{0x1010});
    Send(repeated_pointers,dma,0xe0a,{1});
    // Maxwell3D::ProcessMacroUpload increments the visible instruction_ptr
    // once per uploaded 32-bit word (Lichii), independently of the TU104
    // process-shared code-bank cursor. Repeated SET_POINTER packets select
    // the final base, then six code words advance the guest register.
    const W repeated_code_words=static_cast<W>(Program(0x200,0x272).size());
    if (repeated_pointers.native_3d_failed ||
        engine.regs.reg_array[0x45]!=0x1010+repeated_code_words ||
        engine.regs.reg_array[0x47]!=6 ||
        engine.regs.reg_array[0x272]!=0xfacecafe)
        std::fprintf(stderr,
            "P0_NATIVE_MME_REPEATED_POINTER fired=%u ptr=%08x bind=%08x output=%08x expected_ptr=%08x\\n",
            unsigned(repeated_pointers.native_3d_failed),
            engine.regs.reg_array[0x45], engine.regs.reg_array[0x47],
            engine.regs.reg_array[0x272], 0x1010+repeated_code_words);
    assert(!repeated_pointers.native_3d_failed &&
           engine.regs.reg_array[0x45]==0x1010+repeated_code_words &&
           engine.regs.reg_array[0x47]==6 &&
           engine.regs.reg_array[0x272]==0xfacecafe);
    const auto Count=Tegra::NativeCombinedDraw::VertexCount;
    // Real NVC797 combined draw decoding and the active staged 3D MME owner.
    Send(p,dma,Tegra::NativeCombinedDraw::ControlA,{3});
    Send(p,dma,Tegra::NativeCombinedDraw::ControlB,{2});
    Send(p,dma,Tegra::NativeCombinedDraw::VertexFirst,{5});
    Send(p,dma,0x200,{7});
    Bind(p,dma,0,0x1010,0x200,Count);
    // The guest pointer is first set to 0x1010, then advances once per
    // 32-bit LOAD_MME_INSTRUCTION write, just like upstream Maxwell3D.
    // The shared TU104 code bank separately addresses 96-bit instructions.
    // The position-binding pointer also advances for each binding.
    assert(engine.regs.reg_array[0x45]==0x1010+Program(0x200,Count).size());
    assert(p.native_3d->UploadedWords()==0x1010u*3+Program(0x200,Count).size());
    assert(engine.regs.reg_array[0x47]==1);
    assert(engine.regs.reg_array[0x48]==0x1010);
    assert(engine.shadow_state.reg_array[0x45]==0x1010);
    assert(engine.shadow_state.reg_array[0x47]==0);
    Send(p,dma,0xe00,{1},false);
    assert(engine.draw_manager.draws==0);
    Send(p,dma,0xe00,{2},true);
    assert(engine.draw_manager.draws==1);
    assert(engine.draw_manager.indexed_draws==0);
    assert(engine.draw_manager.last_first==5 && engine.draw_manager.last_count==7);
    // MME_READ observes the visible post-upload word cursor (0x1056),
    // not the initial SET_POINTER value (0x1050) or private RAM offset.
    Bind(p,dma,5,0x1050,0x45,0x270);
    // Upstream Maxwell3D::ProcessMacro keeps the first 0xe0a trigger active.
    // A later odd 0xe7f method is still a FIFO continuation, NOT a new call.
    // The historical native Puller rejected this legal packet sequence.
    Send(p,dma,0xe0a,{1},false);
    Send(p,dma,0xe7f,{2},true);
    assert(engine.regs.reg_array[0x270]==0x1050+Program(0x45,0x270).size());
    Bind(p,dma,6,0x1058,0x47,0x271);
    Send(p,dma,0xe0c,{1});
    assert(engine.regs.reg_array[0x271]==7);
    // Shadow Replay applies the saved pointer, not a malformed live
    // argument. The private code cursor remains separate from the
    // guest-visible LOAD_MME index during shadow replay.
    Send(p,dma,0x49,{0});
    Send(p,dma,0x45,{0x1028});
    Send(p,dma,0x49,{3});
    Send(p,dma,0x45,{0x7fff});
    assert(engine.regs.reg_array[0x45]==0x1028);
    Send(p,dma,0x49,{0});
    // MME_DMA_READ writes shared 0xC00 DRAM from an authenticated guest span.
    Send(p,dma,0x154,{0});
    Send(p,dma,0x155,{0x1000});
    Send(p,dma,0x156,{0});
    Send(p,dma,0x200,{2});
    Bind(p,dma,1,0x1018,0x200,0x157);
    Send(p,dma,0xe02,{1});
    assert(p.native_mme_dram[0]==101 && p.native_mme_dram[1]==202);
    // Lichii/Eglantine clip MME_DMA_READ at the last 0xc00-word DRAM
    // entry. Former Encore rejected the entire native macro, including
    // a valid prefix, when count crossed the end of the DRAM table.
    // Execute the unmodified shipping Puller with real TU104 instructions.
    Puller clipped_dram;
    clipped_dram.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
        &clipped_dram.native_mme_dram);
    Send(clipped_dram,dma,0x154,{0});
    Send(clipped_dram,dma,0x155,{0x1000});
    Send(clipped_dram,dma,0x200,{2});
    Bind(clipped_dram,dma,0,0x1010,0x200,0x157);
    Send(clipped_dram,dma,0x156,{0xbfe});
    Send(clipped_dram,dma,0xe00,{1}); // exact DRAM end
    assert(clipped_dram.native_mme_dram[0xbfe]==101 &&
           clipped_dram.native_mme_dram[0xbff]==202);
    Send(clipped_dram,dma,0x156,{0xbff});
    Send(clipped_dram,dma,0xe00,{1}); // one in-range, one ignored
    assert(clipped_dram.native_mme_dram[0xbfe]==101 &&
           clipped_dram.native_mme_dram[0xbff]==101 &&
           clipped_dram.native_mme_dram[0]==0);
    Send(clipped_dram,dma,0x156,{0xc00});
    Send(clipped_dram,dma,0xe00,{1}); // fully out of DRAM: no-op
    Send(clipped_dram,dma,0x156,{0xffffffffu});
    Send(clipped_dram,dma,0xe00,{1}); // no guest-index wraparound
    assert(!clipped_dram.native_3d_failed &&
           clipped_dram.native_mme_dram[0xbfe]==101 &&
           clipped_dram.native_mme_dram[0xbff]==101 &&
           clipped_dram.native_mme_dram[0]==0);
    // Lichii/Eglantine cap a >0x1000 count, rather than faulting the
    // normal DRAM transfer. The host guest memory exposes exactly that
    // bounded span for this call and no more.
    dma.memory_manager.mapped_words=4096;
    Send(clipped_dram,dma,0x156,{0xbff});
    Send(clipped_dram,dma,0x200,{0x1001});
    // One bounded diagnostic distinguishes a fixture mapping/precondition
    // failure from a bad production MME DMA cap; never weaken assertions.
    std::fprintf(stderr,
        "P0_MME_DMA_BOUNDARY hi=%x lo=%x ram=%x count=%x mapped_words=%zu mapped=%u mode=%u\\n",
        engine.regs.reg_array[0x154],engine.regs.reg_array[0x155],
        engine.regs.reg_array[0x156],engine.regs.reg_array[0x200],
        dma.memory_manager.mapped_words,
        unsigned(dma.memory_manager.IsFullyMappedRange(0x1000,0x4000)),
        unsigned(engine.shadow_state.shadow_ram_control));
    Send(clipped_dram,dma,0xe00,{1});
    dma.memory_manager.mapped_words=4;
    assert(!clipped_dram.native_3d_failed &&
           clipped_dram.native_mme_dram[0xbff]==101);
    // Upstream Lichii/Eglantine cap a single FIFOED DMA to 0x1000 words,
    // but do NOT reject those words just because the original trigger has
    // parameters. This was the PS5-only false "unsupported emitted method"
    // path: 1 trigger argument + 0x1000 DMA words exceeds the old MaxFifo.
    // Execute the production Puller and interpreter, not a copied FIFO model.
    Puller capped_fifo;
    capped_fifo.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
        &capped_fifo.native_mme_dram);
    dma.memory_manager.mapped_words=4096;
    Send(capped_fifo,dma,0x154,{0});
    Send(capped_fifo,dma,0x155,{0x1000});
    Send(capped_fifo,dma,0x45,{0x100});
    Send(capped_fifo,dma,0x46,ProgramFifoedDma(0x1001));
    Send(capped_fifo,dma,0x47,{0});
    Send(capped_fifo,dma,0x48,{0x100});
    // Identify the rejected *guest FIFO admission*, not a generic abort.
    // The host counterfactual below must see this exact production cause.
    try {
        Send(capped_fifo,dma,0xe00,{0xdeadbeef});
    } catch (const std::runtime_error& error) {
        const std::string_view message{error.what()};
        if (message.find("cause=MME DMA load FIFO exhausted") != std::string_view::npos &&
            message.find("macro=0xe00") != std::string_view::npos) {
            std::fprintf(stderr, "P0_FIFOED_4096_REGRESSION\n");
        }
        throw;
    }
    assert(!capped_fifo.native_3d_failed);
    assert(engine.regs.reg_array[0x251]==101 && engine.regs.reg_array[0x252]==202);
    assert(capped_fifo.native_parameters.empty());
    // Unlike the upstream unbounded vector, Encore keeps a 256 KiB
    // per-invocation budget for repeated FIFOED DMA. A malicious guest
    // issuing 16 full-size DMA appends must fail atomically with the
    // precise reason and never publish an earlier register write.
    Puller fifo_budget;
    fifo_budget.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
        &fifo_budget.native_mme_dram);
    std::vector<W> repeat_dma;
    for (unsigned i=0;i<16;++i) {
        const auto insn=FifoedDmaRequest(0x1000);
        repeat_dma.insert(repeat_dma.end(),insn.begin(),insn.end());
    }
    const auto after=Noop();
    repeat_dma.insert(repeat_dma.end(),after.begin(),after.end());
    Send(fifo_budget,dma,0x154,{0});
    Send(fifo_budget,dma,0x155,{0x1000});
    Send(fifo_budget,dma,0x45,{0x120});
    Send(fifo_budget,dma,0x46,repeat_dma);
    Send(fifo_budget,dma,0x47,{0});
    Send(fifo_budget,dma,0x48,{0x120});
    const auto old_dma_register=engine.regs.reg_array[0x158];
    bool budget_rejected=false;
    try { Send(fifo_budget,dma,0xe00,{1}); }
    catch (const std::runtime_error& error) {
        const std::string_view message{error.what()};
        budget_rejected=message.find("cause=MME DMA load FIFO exhausted") !=
                        std::string_view::npos;
        // The rejected 17th FIFO word is the counterexample for the
        // cause-selection mutant. Its first affected path is this budget
        // guard, not the earlier unmapped-range assertion.
        if (!budget_rejected &&
            message.find("cause=unsupported emitted method") != std::string_view::npos &&
            message.find("macro=0xe00") != std::string_view::npos) {
            std::fprintf(stderr, "P0_DMA_CAUSE_MISCLASSIFIED\n");
        }
    }
    assert(budget_rejected && fifo_budget.native_3d_failed);
    assert(engine.regs.reg_array[0x158]==old_dma_register);
    assert(fifo_budget.native_parameters.empty());
    dma.memory_manager.mapped_words=4;
    // Lichii's real NX2 first-image blocker was an MME_DMA_READ_FIFOED
    // dependency. Exercise the shipping Puller and Turing interpreter, not
    // a reconstructed FIFO model: guest ReadBlock injects two values while
    // the macro is running; following instructions must consume both.
    Send(p,dma,0x45,{0x1028});
    Send(p,dma,0x46,ProgramFifoedDma());
    Send(p,dma,0x47,{3});
    Send(p,dma,0x48,{0x1028});
    Send(p,dma,0xe06,{0xdeadbeef});
    assert(engine.regs.reg_array[0x251]==101);
    assert(engine.regs.reg_array[0x252]==202);
    assert(!p.native_3d_failed && p.native_parameters.empty());
    // Upstream Lichii routes every output below 0xe00 through the 3D
    // register owner, including 0x00..0x3f. The shipping Puller must
    // accept such MME outputs without mistaking them for GPFIFO puller
    // commands. The old 0x40 lower bound rejected this valid macro.
    Send(p,dma,0x200,{0xface1234});
    Bind(p,dma,4,0x1040,0x200,0x20);
    Send(p,dma,0xe08,{0});
    assert(engine.regs.reg_array[0x20]==0xface1234);
    assert(!p.native_3d_failed);
    // Recursive MME method output is still invalid and must retire the
    // channel without executing a nested guest macro or mutating state.
    Puller nested;
    nested.native_3d=
        std::make_unique<Tegra::NativeAmpereMacroState>(&nested.native_mme_dram);
    Bind(nested,dma,0,0,0x200,0xe00);
    bool nested_rejected=false;
    try{Send(nested,dma,0xe00,{1});}
    catch(const std::runtime_error&){nested_rejected=true;}
    assert(nested_rejected && nested.native_3d_failed);
    const auto before=p.native_mme_dram;
    // A vanished GMMU range rejects the whole macro and rolls back DRAM.
    Bind(p,dma,2,0x1020,0x200,0x157);
    dma.memory_manager.mapped=false;
    bool refused=false;
    try{Send(p,dma,0xe04,{1});}catch(const std::runtime_error&){refused=true;}
    assert(refused && p.native_3d_failed && p.native_mme_dram==before);
    refused=false;
    try{Send(p,dma,0x200,{4});}catch(const std::runtime_error&){refused=true;}
    assert(refused);
    // The full TU104 DMA address must be checked BEFORE it can alias a
    // low 49-bit GMMU page. A former 0x1ffff mask silently turned high
    // 0x20000:0x1000 into mapped 0:0x1000 and accepted stale/foreign words.
    dma.memory_manager.mapped=true;
    Puller noncanonical;
    noncanonical.native_3d=
        std::make_unique<Tegra::NativeAmpereMacroState>(&noncanonical.native_mme_dram);
    Send(noncanonical,dma,0x154,{0x20000});
    Send(noncanonical,dma,0x155,{0x1000});
    Send(noncanonical,dma,0x156,{0});
    Send(noncanonical,dma,0x200,{1});
    Bind(noncanonical,dma,0,0x1000,0x200,0x157);
    refused=false;
    try { Send(noncanonical,dma,0xe00,{1}); }
    catch (const std::runtime_error& error) {
        const std::string_view message{error.what()};
        refused = message.find("cause=MME DMA guest range unmapped") !=
                      std::string_view::npos &&
                  message.find("macro=0xe00") != std::string_view::npos &&
                  message.find("consumed=") != std::string_view::npos &&
                  message.find(" emitted=") == std::string_view::npos;
        // Exact wrong-cause mutation: a rejected guest DMA has been
        // flattened to the interpreter's generic emitted-method error.
        if (message.find("cause=unsupported emitted method") != std::string_view::npos &&
            message.find("macro=0xe00") != std::string_view::npos &&
            message.find(" emitted=") == std::string_view::npos) {
            std::fprintf(stderr, "P0_DMA_CAUSE_MISCLASSIFIED\n");
        }
    }
    assert(refused && noncanonical.native_3d_failed);
    assert(noncanonical.native_mme_dram[0]==0);
    // The SAME 96-bit interpreter rejection is used for a genuinely
    // forbidden method output. Unlike the failed DMA, this receipt must
    // retain the actual emitted register index. The test binds and runs
    // guest-style code through the production Puller::CallNative3D.
    Puller invalid_emit;
    invalid_emit.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
        &invalid_emit.native_mme_dram);
    Send(invalid_emit,dma,0x200,{0x1234});
    Bind(invalid_emit,dma,0,0x1010,0x200,0xe18);
    bool forbidden_emit_reported=false;
    try { Send(invalid_emit,dma,0xe00,{1}); }
    catch (const std::runtime_error& error) {
        const std::string_view message{error.what()};
        forbidden_emit_reported =
            message.find("cause=unsupported emitted method") !=
                std::string_view::npos &&
            message.find(" emitted=0xe18") != std::string_view::npos &&
            message.find("macro=0xe00") != std::string_view::npos;
    }
    assert(forbidden_emit_reported && invalid_emit.native_3d_failed);
    assert(invalid_emit.native_parameters.empty());
    // The *observed* P0 console invocation was macro=0xe18 pc=0x63
    // consumed=3/3. Its real guest code/target is unavailable here.
    // Reproduce that exact scheduling/receipt SHAPE through the shipping
    // TU104 state and Puller; do not claim these synthetic instructions are
    // the game's uploaded program.
    const auto execute_e18_shape=[&](W emitted_method, bool reject) {
        Puller witness;
        witness.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
            &witness.native_mme_dram);
        Send(witness,dma,0x200,{0x7351a96c});
        std::vector<W> code;
        for (const auto& instruction : {
                 ConsumeGuestParameters(true),
                 ConsumeGuestParameters(false),
                 ReadAndEmit(0x200,emitted_method,true),
                 Noop()}) {
            code.insert(code.end(),instruction.begin(),instruction.end());
        }
        // Macro slot 12 corresponds to C797 method 0xe18; the failing
        // third instruction lives at PC 0x63 (0x61 + 2).
        Send(witness,dma,0x45,{0x61});
        Send(witness,dma,0x46,code);
        Send(witness,dma,0x47,{12});
        Send(witness,dma,0x48,{0x61});
        const auto old_register=engine.regs.reg_array[0x260];
        if (!reject) {
            Send(witness,dma,0xe18,{11,22,33});
            assert(!witness.native_3d_failed);
            assert(engine.regs.reg_array[0x260]==0x7351a96c);
        } else {
            // Different emitted method from invoked macro: the console's
            // old message named 0xe18 only as its invocation register.
            bool precise_rejection=false;
            try { Send(witness,dma,0xe18,{11,22,33}); }
            catch (const std::runtime_error& error) {
                const std::string_view message{error.what()};
                precise_rejection =
                    message.find("cause=unsupported emitted method") != std::string_view::npos &&
                    message.find("macro=0xe18") != std::string_view::npos &&
                    message.find("pc=0x63") != std::string_view::npos &&
                    message.find("consumed=3/3") != std::string_view::npos &&
                    message.find(" emitted=0xe20") != std::string_view::npos;
            }
            assert(precise_rejection && witness.native_3d_failed);
            assert(engine.regs.reg_array[0x260]==old_register);
        }
        assert(witness.native_parameters.empty());
    };
    execute_e18_shape(0x260,false);
    execute_e18_shape(0xe20,true);
    // Same process, another GPU channel: no upload or local binding,
    // yet the second Puller executes the first channel's exact 96-bit
    // TU104 program. Different process code never becomes visible.
    auto same_process=std::make_shared<Tegra::NativeAmpereMacroBanks>();
    auto different_process=std::make_shared<Tegra::NativeAmpereMacroBanks>();
    Puller writer,reader,isolated;
    writer.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
        &writer.native_mme_dram,same_process->graphics);
    reader.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
        &reader.native_mme_dram,same_process->graphics);
    isolated.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
        &isolated.native_mme_dram,different_process->graphics);
    Send(writer,dma,0x200,{0x87654321});
    Bind(writer,dma,0,0x1200,0x200,0x260);
    Send(reader,dma,0xe00,{1});
    assert(engine.regs.reg_array[0x260]==0x87654321);
    assert(!reader.native_3d_failed && reader.native_parameters.empty());
    // Code/position RAM and the code-upload cursor are process-shared.
    // The guest-visible pointer registers remain channel-local; a later
    // SetCodePointer from either channel controls the shared next write.
    // This must match the shipping TU104 CodeBank owner, not the obsolete
    // private-cursor expectation from before the Lichii parity change.
    assert(writer.native_3d->SetCodePointer(10));
    assert(reader.native_3d->SetCodePointer(20));
    assert(writer.native_3d->PushCode(0x11112222));
    assert(reader.native_3d->PushCode(0x33334444));
    assert(same_process->graphics->code[60] == 0x11112222);
    assert(same_process->graphics->code[61] == 0x33334444);
    assert(same_process->graphics->code[30] == 0);
    assert(reader.native_3d->SetCodePointer(10));
    assert(writer.native_3d->PushCode(0x55556666));
    assert(same_process->graphics->code[30] == 0x55556666);
    assert(writer.native_3d->SetPositionPointer(3));
    assert(reader.native_3d->SetPositionPointer(4));
    assert(writer.native_3d->BindPosition(10));
    assert(reader.native_3d->BindPosition(20));
    assert(same_process->graphics->positions[3] == 10);
    assert(same_process->graphics->positions[4] == 20);
    bool separate_refused=false;
    try{Send(isolated,dma,0xe00,{1});}
    catch(const std::runtime_error&){separate_refused=true;}
    assert(separate_refused && isolated.native_3d_failed);
    // Native TU104 resets all macro position entries to PC 0. An
    // implicit entry is valid ONLY after a complete instruction has
    // been uploaded there; a high-bank upload must not synthesize code.
    Puller reset_entry;
    reset_entry.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
        &reset_entry.native_mme_dram);
    Send(reset_entry,dma,0x45,{0});
    Send(reset_entry,dma,0x46,Program(0x200,0x264));
    Send(reset_entry,dma,0x200,{0x12348765});
    Send(reset_entry,dma,0xe10,{1});
    assert(engine.regs.reg_array[0x264]==0x12348765);
    assert(!reset_entry.native_3d_failed);
    Puller high_hole;
    high_hole.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
        &high_hole.native_mme_dram);
    Send(high_hole,dma,0x45,{0x1010});
    Send(high_hole,dma,0x46,Program(0x200,0x264));
    bool high_hole_rejected=false;
    try{Send(high_hole,dma,0xe10,{1});}
    catch(const std::runtime_error&){high_hole_rejected=true;}
    assert(high_hole_rejected && high_hole.native_3d_failed);

    // Native 3D MME emits the four code/position upload methods.
    // These must update TU104 code RAM, not the legacy Maxwell macro bank.
    Puller mme_upload;
    mme_upload.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
        &mme_upload.native_mme_dram);
    const auto injected=Program(0x200,0x269);
    Send(mme_upload,dma,0x200,{0x1040});
    Send(mme_upload,dma,0x201,{injected[0]});
    Send(mme_upload,dma,0x202,{5});
    Send(mme_upload,dma,0x203,{0x1040});
    Bind(mme_upload,dma,0,0x1000,0x200,0x45);
    Bind(mme_upload,dma,1,0x1010,0x201,0x46);
    Bind(mme_upload,dma,2,0x1020,0x202,0x47);
    Bind(mme_upload,dma,3,0x1030,0x203,0x48);
    Send(mme_upload,dma,0xe00,{1});
    assert(engine.regs.reg_array[0x45]==0x1040);
    Send(mme_upload,dma,0xe02,{1});
    assert(mme_upload.native_3d->UploadedWords()==0x1040u*3+1);
    Send(mme_upload,dma,0x46,
         std::vector<W>(injected.begin()+1,injected.end()));
    Send(mme_upload,dma,0xe04,{1});
    Send(mme_upload,dma,0xe06,{1});
    assert(engine.regs.reg_array[0x47]==6);
    assert(engine.regs.reg_array[0x48]==0x1040);
    Send(mme_upload,dma,0xe0a,{1});
    assert(engine.regs.reg_array[0x269]==0x1040);
    assert(!mme_upload.native_3d_failed);

    // A native MME call must read the APPLIED 3D register during shadow
    // Replay. A raw staged write would redirect DMA to 0x2000 (unmapped),
    // even though Maxwell3D actually replays the tracked 0x1000 pointer.
    Puller replay;
    replay.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
        &replay.native_mme_dram);
    Send(replay,dma,0x49,{0});
    Send(replay,dma,0x154,{0});
    Send(replay,dma,0x155,{0x1000});
    Send(replay,dma,0x156,{0});
    Send(replay,dma,0x157,{2});
    Send(replay,dma,0x200,{0x2000});
    Send(replay,dma,0x201,{2});
    Send(replay,dma,0x202,{0x1000});
    Send(replay,dma,0x203,{3});
    Send(replay,dma,0x45,{0x1070});
    Send(replay,dma,0x46,ProgramReplayDma(false));
    Send(replay,dma,0x47,{6});
    Send(replay,dma,0x48,{0x1070});
    Send(replay,dma,0x49,{3});
    Send(replay,dma,0xe0c,{1});
    assert(!replay.native_3d_failed);
    assert(replay.native_mme_dram[0]==101 && replay.native_mme_dram[1]==202);
    // Track -> Replay inside one MME call must use that call's latest
    // shadow write rather than the stale register from the initial mode.
    replay.native_mme_dram.fill(0);
    Send(replay,dma,0x49,{0});
    Send(replay,dma,0x45,{0x1080});
    Send(replay,dma,0x46,ProgramReplayDma(true));
    Send(replay,dma,0x47,{7});
    Send(replay,dma,0x48,{0x1080});
    Send(replay,dma,0xe0e,{1});
    assert(!replay.native_3d_failed);
    assert(replay.native_mme_dram[0]==101 && replay.native_mme_dram[1]==202);
    Send(replay,dma,0x49,{0});

    // Real C797 entry point, not just the standalone overlay helper:
    // first a macro emits a CBUF write, then DMA_READ consumes its bytes.
    // On the unmodified old Puller the DMA sees 101; with the current
    // staging owner it sees 0x4455 before the actual CBUF commit.
    const auto cbuf_dma_owner=[&](bool reject_late) {
        Tegra::Payload cb_payload;
        Tegra::DmaPusher cb_dma;
        cb_dma.channel_state.payload=&cb_payload;
        auto& cb_engine=cb_payload.maxwell_3d;
        cb_engine.cbuf_words=&cb_dma.memory_manager.words;
        Puller cb;
        cb.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
            &cb.native_mme_dram);
        cb.native_mme_dram[0]=0xcafefeedU;
        Send(cb,cb_dma,0x170,{16});       // CBUF size
        Send(cb,cb_dma,0x171,{0});        // CBUF high
        Send(cb,cb_dma,0x172,{0x1000});   // CBUF low
        Send(cb,cb_dma,0x173,{0});        // CBUF byte cursor
        Send(cb,cb_dma,0x154,{0});        // MME_MEM_ADDRESS_A
        Send(cb,cb_dma,0x155,{0x1000});   // MME_MEM_ADDRESS_B
        Send(cb,cb_dma,0x156,{0});        // MME_DREAD DRAM word
        Send(cb,cb_dma,0x201,{0x4455});   // prospective CBUF word
        Send(cb,cb_dma,0x202,{1});        // DMA_READ count
        Send(cb,cb_dma,0x203,{7});        // last register write
        std::vector<W> code;
        const auto append=[&](const std::array<W,3>& instruction) {
            code.insert(code.end(),instruction.begin(),instruction.end());
        };
        append(ReadAndEmit(0x201,0x180,false));
        append(ReadAndEmit(0x202,0x157,!reject_late));
        if (reject_late)
            append(ReadAndEmit(0x203,0xe20,true));
        append(Noop());
        Send(cb,cb_dma,0x45,{0x1400});
        Send(cb,cb_dma,0x46,code);
        Send(cb,cb_dma,0x47,{12});
        Send(cb,cb_dma,0x48,{0x1400});
        assert(cb_dma.memory_manager.words[0]==101);
        assert(cb_engine.regs.reg_array[0x173]==0);
        if (reject_late) {
            bool refused=false;
            try { Send(cb,cb_dma,0xe18,{11,22,33}); }
            catch(const std::runtime_error&) { refused=true; }
            assert(refused && cb.native_3d_failed);
            assert(cb_dma.memory_manager.words[0]==101);
            assert(cb.native_mme_dram[0]==0xcafefeedU);
            assert(cb_engine.regs.reg_array[0x173]==0);
        } else {
            Send(cb,cb_dma,0xe18,{11,22,33});
            assert(!cb.native_3d_failed);
            assert(cb.native_mme_dram[0]==0x4455);
            assert(cb_dma.memory_manager.words[0]==0x4455);
            assert(cb_engine.regs.reg_array[0x173]==4);
        }
    };
    cbuf_dma_owner(false);
    cbuf_dma_owner(true);
    // Native C797's macro invocation window 0xe00..0xfff is readable
    // as zero, matching Lichii and Eglantine (not a rejected MME_READ).
    // Only the ordinary 0x000..0xdff registers are backed by Maxwell3D.
    Puller macro_window;
    macro_window.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
        &macro_window.native_mme_dram);
    Send(macro_window,dma,0x250,{0x12345678});
    Send(macro_window,dma,0x251,{0x87654321});
    Bind(macro_window,dma,0,0x100,0xe00,0x250);
    Bind(macro_window,dma,1,0x110,0xfff,0x251);
    Send(macro_window,dma,0xe00,{1});
    Send(macro_window,dma,0xe02,{1});
    assert(engine.regs.reg_array[0x250]==0 && engine.regs.reg_array[0x251]==0);
    assert(!macro_window.native_3d_failed);
    // Truly out-of-range MME reads (>=0x1000) remain fatal and must
    // not publish a method or reuse an earlier macro's valid state.
    Puller invalid;
    invalid.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(&invalid.native_mme_dram);
    engine.regs.reg_array[0x252]=0xfeedface;
    Bind(invalid,dma,0,0x120,0x1000,0x252);
    refused=false;
    try{Send(invalid,dma,0xe00,{1});}catch(const std::runtime_error&){refused=true;}
    assert(refused && invalid.native_3d_failed && engine.regs.reg_array[0x252]==0xfeedface);
    // Non-native NS1 channels must not enter this Ampere owner.
    Tegra::DmaPusher legacy;
    legacy.channel_state.payload=&payload;
    legacy.channel_state.native=false;
    Send(invalid,legacy,0xe00,{1});
    std::puts("P0_REAL_3D_OWNER_PASS pc_1010=1 split_fifo=1 "
              "combined_draw=1 dma_read=1 dma_dram_clip=1 dma_dram_count_cap=1 dma_fifoed_4k_cap=1 dma_fifoed_aggregate_budget=1 dma_fifoed_consume=1 hole_reject=1 rollback=1 "
              "noncanonical_va_reject=1 dma_vs_method_causes=1 low_engine_method=1 no_recursive_mme=1 "
              "process_code_share=1 process_isolation=1 implicit_pc0=1 high_hole_reject=1 channel_upload_cursors=1 "
              "shadow_replay_dma=1 shadow_replay_transition=1 staged_cbuf_dma=1 staged_cbuf_rollback=1 "
              "upload_register_readback=1 private_word_cursor=1 upload_cursor_shadow_replay=1 cross_register_fifo_3d=1 "
              "mme_read_macro_zero_window=1 bad_read=1 ns1_preserved=1 mme_emitted_native_upload=1 position_upload_overflow_3d=1 repeated_pointer_packet_3d=1");
}
