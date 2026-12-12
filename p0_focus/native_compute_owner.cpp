// GPL-3.0-or-later: compile the unmodified active Puller::CallNativeCompute
// function extracted at CI runtime. Mock only external GPU/QMD submission.
#include <array>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <memory>
#include <map>
#include <span>
#include <utility>
#include <stdexcept>
#include <string_view>
#include <vector>
#include "video_core/native_ampere_macro_state.h"
using u32=std::uint32_t;
#define LOG_ERROR(...) ((void)0)
#define UNIMPLEMENTED_MSG(...) ((void)0)
namespace Tegra::Engines {
enum class EngineID : u32 {};
struct KeplerCompute {
    struct Regs {
        static constexpr std::size_t NUM_REGS=0xcf8;
        std::array<u32,NUM_REGS> reg_array{};
    } regs{};
    std::vector<std::pair<u32,u32>> method_emissions;
    void CallMethod(int&,u32 address,u32 value,bool) {
        if (address>=Regs::NUM_REGS) throw std::runtime_error("legacy register overflow");
        regs.reg_array[address]=value;
        method_emissions.emplace_back(address,value);
    }
};
}
namespace Tegra {
struct Payload { Engines::KeplerCompute kepler_compute{}; };
struct ChannelState { Payload* payload{}; int process_key{1}; };
struct DmaPusher {
    ChannelState channel_state{};
    int system{};
    [[noreturn]] void FailNativeSubmission(const char* reason) {
        throw std::runtime_error(reason);
    }
};
__PRODUCTION_PLAIN_REGISTER_PREDICATE__
}
namespace Service::Nvidia::Devices {
struct NativeGpuChannelRegistry {
    static NativeGpuChannelRegistry& Instance() {
        static NativeGpuChannelRegistry instance;
        return instance;
    }
    bool IsNative(const Tegra::ChannelState*) const {return true;}
    std::map<int,std::shared_ptr<Tegra::NativeAmpereMacroBanks>> banks;
    std::shared_ptr<Tegra::NativeAmpereMacroBanks> AcquireNativeMacroBanks(
        const Tegra::ChannelState* channel) {
        auto& current=banks[channel->process_key];
        if(!current) current=std::make_shared<Tegra::NativeAmpereMacroBanks>();
        return current;
    }
};
}
namespace Tegra::Engines {
class Puller {
public:
    static constexpr u32 NativeComputeLegacyEnd=0xcf8;
    static constexpr u32 NativeComputeRegisterEnd=0xe00;
    Tegra::NativeAmpereMacroState::DataRam native_mme_dram{};
    std::unique_ptr<Tegra::NativeAmpereMacroState> native_3d;
    std::unique_ptr<Tegra::NativeAmpereMacroState> native_compute;
    std::vector<u32> native_compute_parameters;
    std::array<u32,NativeComputeRegisterEnd-NativeComputeLegacyEnd> native_compute_upper_registers{};
    u32 native_compute_macro_method{};
    bool native_compute_failed{};
    unsigned qmd_calls{};
    void CallNativeCompute(Tegra::DmaPusher&,u32,std::span<const u32>,bool,u32);
    void CallNativeComputePacket(Tegra::DmaPusher&,u32,u32,const u32*,u32,u32);
    void ProcessNativeComputeQmd(Tegra::DmaPusher&,u32,u32,u32){++qmd_calls;}
    void ProcessNativeComputeReportSemaphore(Tegra::DmaPusher&,u32){}
    void ProcessNativeComputeInlineQmd(Tegra::DmaPusher&,u32){}
};
__PRODUCTION_COMPUTE_METHOD__
void Puller::CallNativeComputePacket(Tegra::DmaPusher& dma_pusher,u32 method,
                                     u32 subchannel,const u32* base_start,
                                     u32 amount,u32 methods_pending) {
    const EngineID engine = static_cast<EngineID>(0xc7c0);
__PRODUCTION_COMPUTE_MULTI_BRANCH__
}
}
using Tegra::Engines::Puller;
using W=std::uint32_t;
static std::array<W,3> ReadAndEmit(W index,W dest) {
    std::array<W,3> bits{};
    auto field=[&](unsigned start,unsigned width,W value){
        for(unsigned b=0;b<width;++b)if((value>>b)&1u)
            bits[(start+b)/32] |= W{1}<<((start+b)%32);
    };
    field(0,1,1); field(10,5,22);field(15,5,0);
    field(20,5,25);field(25,5,24);field(30,16,index);
    field(51,5,24);field(56,5,24);field(61,5,24);
    field(66,16,dest);field(82,3,6);field(85,4,1);
    return {bits[2],bits[1],bits[0]};
}
static std::array<W,3> Noop() {
    std::array<W,3> bits{};
    auto f=[&](unsigned s){for(unsigned b=0;b<5;++b)
       if((24u>>b)&1u)bits[(s+b)/32] |= W{1}<<((s+b)%32);};
    for(unsigned s:{15u,20u,25u,51u,56u,61u})f(s);
    return {bits[2],bits[1],bits[0]};
}
static std::vector<W> Program(W index,W dest){
    std::vector<W> out;
    for(auto instr:{ReadAndEmit(index,dest),Noop()})
        out.insert(out.end(),instr.begin(),instr.end());
    return out;
}
static void Send(Puller& p,Tegra::DmaPusher& dma,W method,
                 const std::vector<W>& args,bool last=true){
    p.CallNativeCompute(dma,method,args,last,1);
}
static void Upload(Tegra::NativeAmpereMacroState& bank,
                   std::span<const W> words,W pc=0){
    assert(bank.SetCodePointer(pc));
    for(auto w:words)assert(bank.PushCode(w));
    assert(bank.SetPositionPointer(0) && bank.BindPosition(pc));
}
int main(){
    Tegra::Payload payload;
    Tegra::DmaPusher dma;
    dma.channel_state.payload=&payload;
    Puller p;
    // PCAS trigger registers must be readable by the subsequent Compute
    // MME, not merely dispatched. This is native C7C0 state, not the
    // legacy Kepler launch path.
    Send(p,dma,0xae,{0x12345678});
    Send(p,dma,0xaf,{0});
    Send(p,dma,0xb0,{1});
    assert(payload.kepler_compute.regs.reg_array[0xae] == 0x12345678);
    assert(payload.kepler_compute.regs.reg_array[0xaf] == 0);
    assert(payload.kepler_compute.regs.reg_array[0xb0] == 1);
    Send(p,dma,0xcf8,{0xabcd1234});
    Send(p,dma,0xdff,{0xaaa,0x76543210});
    assert(p.native_compute_upper_registers[0]==0xabcd1234);
    assert(p.native_compute_upper_registers[0xdff-0xcf8]==0x76543210);
    p.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(&p.native_mme_dram);
    const auto graphics=Program(0xdff,0x250);
    Upload(*p.native_3d,graphics,0x1010);
    Send(p,dma,0xe00,{0x11});
    assert(payload.kepler_compute.regs.reg_array[0x250]==0x76543210);
    assert(!p.native_compute);
    Send(p,dma,0xe00,{0x22},false);
    Send(p,dma,0xe00,{0x33},true);
    assert(payload.kepler_compute.regs.reg_array[0x250]==0x76543210);
    // The first trigger selects the program. Any later macro-register write,
    // including odd 0xe7f, continues its FIFO until the final packet.
    Send(p,dma,0xe00,{0x22},false);
    Send(p,dma,0xe7f,{0x33},true);
    assert(payload.kepler_compute.regs.reg_array[0x250]==0x76543210);
    assert(!p.native_compute_failed);
    const auto compute=Program(0xcf8,0x251);
    Send(p,dma,0x45,{0});
    Send(p,dma,0x46,compute);
    Send(p,dma,0x47,{0});
    Send(p,dma,0x48,{0});
    Send(p,dma,0xe00,{0x44});
    assert(payload.kepler_compute.regs.reg_array[0x251]==0xabcd1234);
    assert(p.native_compute && p.native_compute.get()!=p.native_3d.get());
    // Channel B does not upload compute code or bind a position. It
    // executes the code bank populated by A through the real Puller.
    Puller second;
    Send(second,dma,0xcf8,{0x99887766});
    Send(second,dma,0x45,{0});
    Send(second,dma,0xe00,{0x55});
    assert(second.native_compute && !second.native_compute_failed);
    assert(payload.kepler_compute.regs.reg_array[0x251]==0x99887766);
    assert(second.native_mme_dram==Tegra::NativeAmpereMacroState::DataRam{});
    // MME writes to a native PCAS register must be published before the
    // native trigger: both a later guest register read and a separate MME
    // invocation must see the just-written argument.
    Puller pcas_writer;
    pcas_writer.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
        &pcas_writer.native_mme_dram);
    Upload(*pcas_writer.native_3d,Program(0x250,0xaf));
    Send(pcas_writer,dma,0x250,{0x2468ace0});
    Send(pcas_writer,dma,0xe00,{0});
    assert(payload.kepler_compute.regs.reg_array[0xaf]==0x2468ace0);
    Puller pcas_reader;
    pcas_reader.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
        &pcas_reader.native_mme_dram);
    Upload(*pcas_reader.native_3d,Program(0xaf,0x267));
    Send(pcas_reader,dma,0xe00,{0});
    assert(payload.kepler_compute.regs.reg_array[0x267]==0x2468ace0);
    assert(!pcas_writer.native_compute_failed && !pcas_reader.native_compute_failed);

    // A brand-new Compute-only channel has NOT uploaded its own program.
    // It must execute the 3D code bank uploaded by another channel of
    // this process, never an unrelated (and possibly already populated)
    // Compute code bank.
    auto shared_banks=Service::Nvidia::Devices::NativeGpuChannelRegistry::Instance()
                          .AcquireNativeMacroBanks(&dma.channel_state);
    assert(shared_banks);
    Tegra::NativeAmpereMacroState::DataRam graphics_dram{};
    Tegra::NativeAmpereMacroState graphics_upload{&graphics_dram,shared_banks->graphics};
    Upload(graphics_upload,Program(0xcf8,0x263));
    Puller graphics_fallback;
    Send(graphics_fallback,dma,0xcf8,{0x55667788});
    Send(graphics_fallback,dma,0xe00,{0});
    assert(graphics_fallback.native_3d && !graphics_fallback.native_compute);
    assert(!graphics_fallback.native_compute_failed);
    assert(payload.kepler_compute.regs.reg_array[0x263]==0x55667788);
    // Lichii and Eglantine have 0x1000 native Compute register entries.
    // 0xe00..0xfff are macro-call methods, not published as ordinary
    // registers; MME_READ must observe zero, never reject a valid operand.
    for (W index : {0xe00u,0xeffu,0xfffu}) {
        Puller macro_window;
        macro_window.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
            &macro_window.native_mme_dram);
        Upload(*macro_window.native_3d,Program(index,0x26a));
        payload.kepler_compute.regs.reg_array[0x26a]=0xdeadbeef;
        Send(macro_window,dma,0xe00,{0});
        assert(!macro_window.native_compute_failed);
        assert(payload.kepler_compute.regs.reg_array[0x26a]==0);
    }
    Puller bad;
    bad.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(&bad.native_mme_dram);
    const auto invalid=Program(0x1000,0x252);
    Upload(*bad.native_3d,invalid);
    bool rejected=false;
    try { Send(bad,dma,0xe00,{0}); }
    catch (const std::runtime_error& error) {
        const std::string_view message{error.what()};
        rejected = message.find("cause=invalid guest MME register read") !=
                       std::string_view::npos &&
                   message.find("macro=0xe00") != std::string_view::npos &&
                   message.find("pc=0x") != std::string_view::npos &&
                   message.find("consumed=") != std::string_view::npos;
    }
    assert(rejected && bad.native_compute_failed);
    assert(payload.kepler_compute.regs.reg_array[0x252]==0);
    // A valid state read followed by a forbidden emitted method must retain
    // the interpreter's own first error, not be misreported as a bad read.
    Puller bad_emit;
    bad_emit.native_3d = std::make_unique<Tegra::NativeAmpereMacroState>(
        &bad_emit.native_mme_dram);
    Upload(*bad_emit.native_3d, Program(0x250,0xe00));
    rejected = false;
    try { Send(bad_emit,dma,0xe00,{0}); }
    catch (const std::runtime_error& error) {
        const std::string_view message{error.what()};
        rejected = message.find("cause=unsupported emitted method") !=
                       std::string_view::npos &&
                   message.find("macro=0xe00") != std::string_view::npos &&
                   message.find("consumed=") != std::string_view::npos;
    }
    assert(rejected && bad_emit.native_compute_failed);
    Puller unbound;
    Tegra::DmaPusher other_process;
    other_process.channel_state.payload=&payload;
    other_process.channel_state.process_key=2;
    Send(unbound,other_process,0x45,{0});
    rejected=false;
    try{Send(unbound,other_process,0xe00,{0});}
    catch(const std::runtime_error&){rejected=true;}
    assert(rejected && unbound.native_compute_failed);

    // Uninitialized TU104 position RAM defaults to PC 0. Verify the
    // real Compute Puller can invoke a different implicit entry only
    // after a complete instruction is uploaded at that address.
    Tegra::DmaPusher implicit_dma;
    implicit_dma.channel_state.payload=&payload;
    implicit_dma.channel_state.process_key=3;
    Puller implicit;
    Send(implicit,implicit_dma,0xcf8,{0x42426677});
    Send(implicit,implicit_dma,0x45,{0});
    Send(implicit,implicit_dma,0x46,Program(0xcf8,0x265));
    Send(implicit,implicit_dma,0xe10,{1});
    assert(payload.kepler_compute.regs.reg_array[0x265]==0x42426677);
    assert(implicit.native_compute && !implicit.native_compute_failed);
    Tegra::DmaPusher high_dma;
    high_dma.channel_state.payload=&payload;
    high_dma.channel_state.process_key=4;
    Puller high_hole;
    Send(high_hole,high_dma,0x45,{0x1010});
    Send(high_hole,high_dma,0x46,Program(0xcf8,0x265));
    bool high_hole_rejected=false;
    try{Send(high_hole,high_dma,0xe10,{1});}
    catch(const std::runtime_error&){high_hole_rejected=true;}
    assert(high_hole_rejected && high_hole.native_compute_failed);

    // GPFIFO permits 8191-word batches, independently from the 4096-word
    // execution FIFO. Exercise the unmodified C7C0 packet dispatch branch.
    Tegra::DmaPusher large_dma;
    large_dma.channel_state.payload=&payload;
    large_dma.channel_state.process_key=6;
    Puller large;
    Send(large,large_dma,0x45,{0});
    const auto long_code = std::vector<W>(5000,0);
    large.CallNativeComputePacket(large_dma,0x46,1,long_code.data(),
                                  static_cast<u32>(long_code.size()),
                                  static_cast<u32>(long_code.size()));
    assert(large.native_compute && large.native_compute->UploadedWords()==5000);
    bool too_large_rejected=false;
    const auto oversized = std::vector<W>(0x2000,0);
    try {
        large.CallNativeComputePacket(large_dma,0x46,1,oversized.data(),
                                      static_cast<u32>(oversized.size()),
                                      static_cast<u32>(oversized.size()));
    } catch (const std::runtime_error&) { too_large_rejected=true; }
    assert(too_large_rejected && !large.native_compute_failed);
    bool null_data_rejected=false;
    try { large.CallNativeComputePacket(large_dma,0x46,1,nullptr,5,5); }
    catch (const std::runtime_error&) { null_data_rejected=true; }
    assert(null_data_rejected && large.native_compute->UploadedWords()==5000);

    // C7C0 uploads are also readable registers. The real Lichii Compute
    // owner records 0x45..0x48 before applying code/position RAM changes.
    // The guest MME must see these values via MME_READ, not just the bank.
    Tegra::DmaPusher upload_dma;
    upload_dma.channel_state.payload=&payload;
    upload_dma.channel_state.process_key=5;
    Puller upload_reader;
    const auto upload_program=Program(0x45,0x269);
    Send(upload_reader,upload_dma,0x45,{0x40});
    Send(upload_reader,upload_dma,0x46,upload_program);
    Send(upload_reader,upload_dma,0x47,{5});
    Send(upload_reader,upload_dma,0x48,{0x40});
    assert(payload.kepler_compute.regs.reg_array[0x45]==0x40);
    assert(payload.kepler_compute.regs.reg_array[0x46]==upload_program.back());
    assert(payload.kepler_compute.regs.reg_array[0x47]==5);
    assert(payload.kepler_compute.regs.reg_array[0x48]==0x40);
    Send(upload_reader,upload_dma,0xe0a,{0});
    assert(payload.kepler_compute.regs.reg_array[0x269]==0x40);
    assert(!upload_reader.native_compute_failed);

    // Native C7C0 macro-emitted 0x45..0x48 must publish code and
    // positions to the TU104 bank, never only Kepler's NS1 registers.
    Tegra::DmaPusher emitted_dma;
    emitted_dma.channel_state.payload=&payload;
    emitted_dma.channel_state.process_key=7;
    Puller emitted;
    const auto new_program=Program(0x200,0x269);
    Send(emitted,emitted_dma,0x200,{0x40});
    Send(emitted,emitted_dma,0x201,{new_program[0]});
    Send(emitted,emitted_dma,0x202,{5});
    Send(emitted,emitted_dma,0x203,{0x40});
    const auto bind_emitter=[&](W entry,W pc,W source,W target) {
        Send(emitted,emitted_dma,0x45,{pc});
        Send(emitted,emitted_dma,0x46,Program(source,target));
        Send(emitted,emitted_dma,0x47,{entry});
        Send(emitted,emitted_dma,0x48,{pc});
    };
    bind_emitter(0,0x100,0x200,0x45);
    bind_emitter(1,0x110,0x201,0x46);
    bind_emitter(2,0x120,0x202,0x47);
    bind_emitter(3,0x130,0x203,0x48);
    Send(emitted,emitted_dma,0xe00,{0});
    assert(payload.kepler_compute.regs.reg_array[0x45]==0x40);
    Send(emitted,emitted_dma,0xe02,{0});
    const auto emitted_banks=Service::Nvidia::Devices::NativeGpuChannelRegistry::Instance()
                                 .AcquireNativeMacroBanks(&emitted_dma.channel_state);
    assert(emitted_banks && emitted_banks->compute->code[0x40u*3]==new_program[0]);
    Send(emitted,emitted_dma,0x46,
         std::vector<W>(new_program.begin()+1,new_program.end()));
    Send(emitted,emitted_dma,0xe04,{0});
    Send(emitted,emitted_dma,0xe06,{0});
    for (std::size_t i=0;i<new_program.size();++i)
        assert(emitted_banks->compute->code[0x40u*3+i]==new_program[i]);
    assert(emitted_banks->compute->positions[5]==0x40);
    assert(payload.kepler_compute.regs.reg_array[0x47]==5);
    assert(payload.kepler_compute.regs.reg_array[0x48]==0x40);
    Send(emitted,emitted_dma,0xe0a,{0});
    assert(payload.kepler_compute.regs.reg_array[0x269]==0x40);
    assert(!emitted.native_compute_failed);

    // A graphics-bank fallback MME may itself emit 0x45 as the FIRST
    // compute upload. That must switch the owner to the process-shared
    // Compute code bank rather than mutating the old graphics bank.
    Tegra::DmaPusher fallback_dma;
    fallback_dma.channel_state.payload=&payload;
    fallback_dma.channel_state.process_key=8;
    Puller fallback_upload;
    fallback_upload.native_3d=std::make_unique<Tegra::NativeAmpereMacroState>(
        &fallback_upload.native_mme_dram);
    Upload(*fallback_upload.native_3d,Program(0x200,0x45));
    Send(fallback_upload,fallback_dma,0xe00,{0});
    assert(fallback_upload.native_compute);
    assert(fallback_upload.native_compute->UploadedWords()==0);
    Send(fallback_upload,fallback_dma,0x46,new_program);
    Send(fallback_upload,fallback_dma,0x47,{5});
    Send(fallback_upload,fallback_dma,0x48,{0x40});
    Send(fallback_upload,fallback_dma,0xe0a,{0});
    assert(payload.kepler_compute.regs.reg_array[0x269]==0x40);
    assert(!fallback_upload.native_compute_failed);

    // Lichii nx2 src/tests/video_core/list_macro_trace.cpp (GPL-3.0),
    // real captured Compute MME 0xe74/0xe7a. Unlike a fabricated 96-bit
    // instruction, this pair preserves a GPU producer's DRAM words and
    // later emits them through the guest Compute inline upload register.
    // The test executes Encore's actual Puller::CallNativeCompute twice:
    // first with the three LOAD parameters, then with the two address
    // words. The independently bound macros share one channel DRAM.
    const std::vector<W> captured_store{
        0x00000087,0xb9c7c008,0x399c7f01,
        0x00000003,0x18c00008,0xb99c7f00};
    const std::vector<W> captured_reader{
        0x00740003,0x18c00018,0xb18c0000,
        0x00740003,0x18c00018,0xf18c0000,
        0x00d40107,0x18c0001b,0x318c0000,
        0x003801b7,0x18c00008,0x319c7800,
        0x003801b7,0x18c00008,0x719c7800,
        0x003801b7,0x18c00008,0xb19c7801,
        0x00000003,0x18c00000,0x318c0000};
    Puller captured;
    Send(captured,dma,0x45,{0x40});
    Send(captured,dma,0x46,captured_store);
    Send(captured,dma,0x47,{(0xe74-0xe00)/2});
    Send(captured,dma,0x48,{0x40});
    Send(captured,dma,0x45,{0x60});
    Send(captured,dma,0x46,captured_reader);
    Send(captured,dma,0x47,{(0xe7a-0xe00)/2});
    Send(captured,dma,0x48,{0x60});
    Send(captured,dma,0xe74,{8,1,1});
    assert(captured.native_mme_dram[0x20]==8);
    assert(captured.native_mme_dram[0x21]==1);
    assert(captured.native_mme_dram[0x22]==1);
    payload.kepler_compute.regs.reg_array[0x60]=12;
    payload.kepler_compute.regs.reg_array[0x61]=1;
    payload.kepler_compute.method_emissions.clear();
    Send(captured,dma,0xe7a,{0x12,0x34560000});
    std::vector<W> upload;
    for(const auto& [address,value]:payload.kepler_compute.method_emissions)
        if(address==0x6d)upload.push_back(value);
    assert((upload==std::vector<W>{8,1,1}));
    assert(!captured.native_compute_failed);
    // The same native TU104 code-RAM contract applies to C7C0. Use a
    // different process identity so existing shared-bank tests are intact.
    Tegra::DmaPusher ignore_dma;
    ignore_dma.channel_state.payload=&payload;
    ignore_dma.channel_state.process_key=0x5eed;
    Puller ignored_code;
    Send(ignored_code,ignore_dma,0x45,{0x2aab});
    Send(ignored_code,ignore_dma,0x46,{0xdeadbeef,0xfeedface});
    Send(ignored_code,ignore_dma,0x45,{0x55555556});
    Send(ignored_code,ignore_dma,0x46,{0x12345678});
    assert(ignored_code.native_compute && !ignored_code.native_compute_failed &&
           ignored_code.native_compute->UploadedWords()==0);
    Send(ignored_code,ignore_dma,0x45,{0x1010});
    Send(ignored_code,ignore_dma,0x46,Program(0x250,0x26b));
    assert(!ignored_code.native_compute_failed &&
           ignored_code.native_compute->UploadedWords()==
               0x1010u*3+Program(0x250,0x26b).size());
    // C7C0: uploading a non-executable PC is allowed; attempting to
    // execute it remains a fatal, bounded MME rejection. Unlike C797,
    // the private compute bind cursor stops advancing outside the table.
    Send(ignored_code,ignore_dma,0x47,{0x80});
    Send(ignored_code,ignore_dma,0x48,{0xdeadbeef,0xfeedface});
    assert(!ignored_code.native_compute_failed);
    Send(ignored_code,ignore_dma,0x47,{0x7f});
    Send(ignored_code,ignore_dma,0x48,{0xffffffff,0x1010});
    assert(!ignored_code.native_compute_failed);
    bool invalid_compute_position_executed=false;
    try{Send(ignored_code,ignore_dma,0xffe,{1});}
    catch(const std::runtime_error&){invalid_compute_position_executed=true;}
    assert(invalid_compute_position_executed && ignored_code.native_compute_failed);
    // C7C0 non-incrementing pointer packets follow Lichii's per-word
    // CallMethod contract, including selecting the final private-bank PC.
    Tegra::DmaPusher repeat_dma;
    repeat_dma.channel_state.payload=&payload;
    repeat_dma.channel_state.process_key=0x5eef;
    Puller repeated_pointers;
    Send(repeated_pointers,repeat_dma,0x250,{0xbadc0ffe});
    Send(repeated_pointers,repeat_dma,0x45,{0x2aab,0x40});
    Send(repeated_pointers,repeat_dma,0x46,Program(0x250,0x26c));
    Send(repeated_pointers,repeat_dma,0x47,{0x80,4});
    Send(repeated_pointers,repeat_dma,0x48,{0x40});
    Send(repeated_pointers,repeat_dma,0xe08,{0});
    assert(!repeated_pointers.native_compute_failed &&
           payload.kepler_compute.regs.reg_array[0x45]==0x40 &&
           payload.kepler_compute.regs.reg_array[0x47]==4 &&
           payload.kepler_compute.regs.reg_array[0x26c]==0xbadc0ffe);
    std::puts("P0_REAL_COMPUTE_OWNER_PASS shared_fallback=1 private_bank=1 high_regs=1 "
              "pc_1010=1 split_fifo=1 invalid_read=1 unbound_rejected=1 "
              "upstream_captured_dram_to_inline=1 cross_channel_code=1 "
              "cross_process_isolation=1 graphics_fallback_bank=1 "
              "pcas_trigger_state=1 mme_pcas_readback=1 cross_register_fifo_compute=1 "
              "implicit_pc0=1 high_hole_reject=1 compute_first_error_frontier=1 "
               "upload_registers_readable_compute=1 packet_13bit_batched_upload=1 "
              "compute_mme_emitted_upload=1 emitted_bank_switch=1 "
              "compute_mme_read_macro_zero_window=1 position_upload_overflow_compute=1 repeated_pointer_packet_compute=1");
}
