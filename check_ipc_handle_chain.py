#!/usr/bin/env python3
"""Join actual Syncpt/GPU service methods, active IPC writer and libounce reader.
Handle table, guest memory, response header construction and service factories
are simulated. No claim of full kernel, graphics or firmware qualification."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

root=Path(sys.argv[1]).resolve()/"encore-active/eden/src"
lib=Path(sys.argv[2]).resolve()/"nx/include"
previous=(Path(__file__).parent/"check_ipc_handle_methods.py").read_text()
# Reuse the already-qualified service-method harness; do not copy production methods.
base=previous.split('fixture = r"""',1)[1].split('int main() {',1)[0]
service=root/"core/hle/service/am/service"
gsv=(service/"graphics_supervisor.cpp").read_text()
gpu=(service/"gpu_session.cpp").read_text()
ipc=(root/"core/hle/service/hle_ipc.cpp").read_text()
def extract(s,a,b):
    assert s.count(a)==1,a
    start=s.index(a)
    return s[start:s.index(b,start)]
writer=extract(ipc,"Result HLERequestContext::WriteToOutgoingCommandBuffer()",
               "std::vector<u8> HLERequestContext::ReadBufferCopy(")
destructor=extract(ipc,"HLERequestContext::~HLERequestContext()",
                   "Result HLERequestContext::ConvertToDomainOnRequestEnd()").strip()
base=base.replace("__SLOT__",extract(gsv,"void GetSlotEvent(HLERequestContext& ctx) {","void RequestSlotEvent(HLERequestContext& ctx) {"))
base=base.replace("__NOTIFY__",extract(gpu,"void IGpuSession::GetNotificationEvent(","std::shared_ptr<Nvidia::Devices::nvhost_as_gpu>\nIGpuSession::ResolveOpenedAddressSpace("))
base=base.replace("__WORKER__",extract(gpu,"void IGpuSession::AcquireWorker(","void IGpuSession::GetNotificationRange("))
base=base.replace("#include <array>","#include <array>\n#include <algorithm>\n#include <vector>\n#include <utility>\n#include <cstring>\n#include <cstddef>")
base=base.replace("ResultOutOfResource{3}, ResultInvalidState{4};","ResultOutOfResource{3}, ResultInvalidState{4}, ResultOutOfMemory{5}, ResultInvalidCurrentMemory{6};")
infra=r"""
using Handle=u32;
extern "C" void build_header(u32*,u32,u32,u32);
extern "C" void load_tls(const u32*,std::size_t);
extern "C" u32 read_handle(unsigned);
template<class F> struct OnExit { F f; ~OnExit(){f();} };
struct OnExitTag {};
template<class F> OnExit<F> operator+(OnExitTag,F f){return {std::move(f)};}
#define JOIN_(a,b) a##b
#define JOIN(a,b) JOIN_(a,b)
#define SCOPE_EXIT auto JOIN(scope_,__LINE__)=OnExitTag{}+[&]()
#define R_TRY(x) do { auto r=(x); if(!r.IsSuccess()) return r; } while(false)
namespace IPC { constexpr unsigned MAX_OUTGOING_COPY_OBJECTS=8, MAX_OUTGOING_MOVE_OBJECTS=8; }
struct Table {
    std::array<Kernel::Ref*,32> live{};
    std::array<bool,32> reserved{};
    unsigned budget{31};
    Result Reserve(int&,Handle* out){
        if(!budget)return Kernel::ResultOutOfResource;
        for(unsigned i=1;i<live.size();++i) if(!live[i]&&!reserved[i]){
            reserved[i]=true;--budget;*out=i;return ResultSuccess;
        }
        return Kernel::ResultOutOfResource;
    }
    void Unreserve(int&,Handle h){assert(reserved[h]&&!live[h]);reserved[h]=false;++budget;}
    void Register(int& k,Handle h,Kernel::Ref* p){assert(reserved[h]&&!live[h]);assert(p->Open(k));reserved[h]=false;live[h]=p;}
    void Close(int& k,Handle h){assert(live[h]);live[h]->Close(k);live[h]=nullptr;++budget;}
    unsigned Count()const{return std::count_if(live.begin(),live.end(),[](auto p){return p!=nullptr;});}
    unsigned Pending()const{return std::count(reserved.begin(),reserved.end(),true);}
};
struct Process {Table table;Table& GetHandleTable(){return table;}};
struct Thread {Process* process{};Process* GetOwnerProcess(){return process;} u32 GetTlsAddress(){return 0;}};
struct Memory {
    bool fail{};
    bool WriteBlock(u32,const u32* data,std::size_t bytes){
        if(fail)return false;
        load_tls(data,bytes);return true;
    }
};
struct Manager {
    std::mutex domain_mutex;bool is_domain{true};unsigned domain_pending_replies{};
    std::vector<std::shared_ptr<int>> domain_handlers;
    bool ReserveDomainHandlers(std::size_t){return true;}
    void FinishDomainReplyReservation(std::size_t first,std::size_t count,bool ok){
        assert(domain_pending_replies);--domain_pending_replies;
        if(!ok){assert(first+count==domain_handlers.size());domain_handlers.resize(first);}
    }
};
"""
base=base.replace("struct HLERequestContext {",infra+"\nstruct HLERequestContext {",1)
base=base.replace("    std::array<u32,3> packet;",r"""    std::array<u32,3> packet;
    int kernel{};
    Process process;
    Thread thread_storage{&process};
    Thread* thread{&thread_storage};
    Memory memory;
    std::shared_ptr<Manager> manager=std::make_shared<Manager>();
    std::shared_ptr<Manager> GetManager(){return manager;}
    bool HasDomainMessageHeader(){return true;}
    std::array<u32,64> cmd_buf{};
    unsigned handles_offset{3},domain_offset{20},write_size{};
    std::vector<Kernel::Ref*> outgoing_copy_objects,outgoing_move_objects;
    std::vector<std::shared_ptr<int>> outgoing_domain_objects;
    ~HLERequestContext();
    Result WriteToOutgoingCommandBuffer();
    Result Publish(){
        cmd_buf.fill(0);
        build_header(cmd_buf.data(),copies,moves,result);
        write_size=4+copies+moves;
        auto r=WriteToOutgoingCommandBuffer();
        queued=nullptr;
        return r;
    }""",1)
# distinguish the service-produced object queues before invoking the real writer
base=base.replace("        queued = p;\n    }\n    void AddCopyObject", "        queued = p;\n        outgoing_move_objects.push_back(p);\n    }\n    void AddCopyObject",1)
base=base.replace("        queued = p;\n    }\n    Kernel::Ref* Take", "        queued = p;\n        outgoing_copy_objects.push_back(p);\n    }\n    Kernel::Ref* Take",1)
main=r"""
int main(){
    using Service::AM::IGpuSession;
    SyncFixture sync;
    IGpuSession gpu;
    HLERequestContext c({0x26,1,1});
    auto& table=c.process.table;
    auto& event=sync.events[1].readable;
    // Producer -> actual writer -> original reader -> simulated handle-table close.
    sync.GetSlotEvent(c); assert(c.Publish().IsSuccess());
    auto h1=read_handle(2);
    assert(h1&&table.live[h1]==&event&&event.refs==2&&table.Pending()==0);
    sync.GetSlotEvent(c); assert(c.Publish().IsSuccess());
    auto h2=read_handle(2);
    assert(h2&&h1!=h2&&table.live[h2]==&event&&event.refs==3);
    table.Close(c.kernel,h1);table.Close(c.kernel,h2);assert(event.refs==1);
    // Alternate services using the same process handle table.
    c.packet={0x1c,1,3};gpu.GetNotificationEvent(c);assert(c.Publish().IsSuccess());
    auto h3=read_handle(2);auto* notification=&gpu.m_shared->events[3]->readable;
    assert(h3&&table.live[h3]==notification&&notification->refs==2);
    gpu.m_protocol_version=4;gpu.m_worker=std::make_shared<int>(1);
    c.packet={0x26,0,0};gpu.AcquireWorker(c);assert(c.Publish().IsSuccess());
    auto h4=read_handle(2);auto* worker=&gpu.system.pool[0];
    assert(h4&&h4!=h3&&table.live[h4]==worker&&worker->refs==1);
    table.Close(c.kernel,h3);assert(notification->refs==1&&worker->refs==1);
    table.Close(c.kernel,h4);assert(worker->refs==0&&table.Count()==0);
    std::cout<<"SERVICE_WRITER_READER_PASS syncpt22 gpu12 gpu22 shared_table independent_close\n";
    // COPY and MOVE in one reply; ensure the two slots and ownership are independent.
    Kernel::KReadableEvent copy,move;
    assert(move.Open(c.kernel));
    c.outgoing_copy_objects.push_back(&copy);c.outgoing_move_objects.push_back(&move);
    c.copies=1;c.moves=1;c.result=0;
    assert(c.Publish().IsSuccess());
    auto hc=read_handle(1),hm=read_handle(2);
    assert(hc&&hm&&hc!=hm&&table.live[hc]==&copy&&table.live[hm]==&move);
    assert(copy.refs==2&&move.refs==2);
    table.Close(c.kernel,hc);table.Close(c.kernel,hm);
    assert(copy.refs==1&&move.refs==1&&table.Count()==0);
    std::cout<<"MIXED_COPY_MOVE_PASS reader_selection separate_refs\n";
    // Failure after COPY reservation, then failed guest publication.
    for(bool tls_failure:{false,true}){
        assert(move.Open(c.kernel));
        c.outgoing_copy_objects.push_back(&copy);c.outgoing_move_objects.push_back(&move);
        c.copies=1;c.moves=1;c.result=0;
        table.budget=tls_failure?31:1;c.memory.fail=tls_failure;
        assert(c.Publish().raw==(tls_failure?Kernel::ResultInvalidCurrentMemory.raw:Kernel::ResultOutOfResource.raw));
        assert(table.Count()==0&&table.Pending()==0&&copy.refs==1&&move.refs==1);
        assert(c.outgoing_move_objects.empty()&&c.outgoing_copy_objects.empty());
    }
    c.memory.fail=false;table.budget=31;
    // Actual producer MOVE is also rolled back on transport failure.
    c.packet={0x26,1,1};sync.GetSlotEvent(c);c.memory.fail=true;
    assert(c.Publish().raw==Kernel::ResultInvalidCurrentMemory.raw&&event.refs==1&&table.Count()==0&&table.Pending()==0);
    c.memory.fail=false;sync.GetSlotEvent(c);assert(c.Publish().IsSuccess());
    auto again=read_handle(2);assert(again&&table.live[again]==&event);
    table.Close(c.kernel,again);assert(event.refs==1);
    std::cout<<"TRANSPORT_ROLLBACK_PASS capacity tls_failure producer_retry\n";
    // Exercise the actual production destructor after abandoning a reply.
    // The objects outlive the context, as service-owned references do.
    {
        Kernel::KReadableEvent borrowed, retained;
        {
            HLERequestContext abandoned({0,0,0});
            assert(retained.Open(abandoned.kernel));
            assert(retained.Open(abandoned.kernel));
            abandoned.outgoing_copy_objects.push_back(&borrowed);
            abandoned.outgoing_move_objects={&retained,nullptr,&retained};
            assert(retained.refs==3);
        }
        assert(borrowed.refs==1&&retained.refs==1);
        std::cout<<"ABANDON_MIXED_REFS_PASS duplicate_move null_slot borrowed_copy\n";
    }
    {
        Kernel::KClientSession fresh;
        {
            HLERequestContext abandoned({0,0,0});
            abandoned.AddMoveObject(&fresh);
        }
        assert(fresh.refs==0);
        std::cout<<"ABANDON_NEW_SESSION_PASS\n";
    }
    // A real publication or rollback must drain ownership before destruction.
    for(unsigned mode=0;mode<3;++mode){
        Kernel::KReadableEvent borrowed, retained;
        {
            HLERequestContext ending({0,0,0});
            assert(retained.Open(ending.kernel));
            ending.outgoing_copy_objects.push_back(&borrowed);
            ending.outgoing_move_objects.push_back(&retained);
            ending.copies=1;ending.moves=1;ending.result=0;
            ending.process.table.budget=mode==1?1:31;
            ending.memory.fail=mode==2;
            auto published=ending.Publish();
            if(mode==0){
                assert(published.IsSuccess());
                auto c1=read_handle(1),m1=read_handle(2);
                assert(c1&&m1&&borrowed.refs==2&&retained.refs==2);
                ending.process.table.Close(ending.kernel,c1);
                ending.process.table.Close(ending.kernel,m1);
            }else{
                assert(published.raw==(mode==1?Kernel::ResultOutOfResource.raw:Kernel::ResultInvalidCurrentMemory.raw));
            }
            assert(ending.outgoing_move_objects.empty());
            assert(ending.process.table.Count()==0&&ending.process.table.Pending()==0);
            assert(borrowed.refs==1&&retained.refs==1);
        }
        assert(borrowed.refs==1&&retained.refs==1);
        std::cout<<"DESTRUCTOR_AFTER_PUBLICATION_PASS mode="<<mode<<"\n";
    }
}
"""
reader=r"""
#include <assert.h>
#include <string.h>
#define LIBNX_HOST_TEST_TLS 1
#include <switch/sf/tipc.h>
static _Alignas(16) u32 tls_words[64];
void* armGetTls(void){return tls_words;}
void load_tls(const u32* data,size_t bytes){assert(bytes<=sizeof(tls_words));memset(tls_words,0,sizeof(tls_words));memcpy(tls_words,data,bytes);}
void build_header(u32* words,u32 copies,u32 moves,u32 result){
    HipcHeader header={0};
    HipcSpecialHeader special={0};
    header.has_special_header=1;header.num_data_words=1;
    special.num_copy_handles=copies;special.num_move_handles=moves;
    memcpy(words,&header,sizeof(header));memcpy(words+2,&special,sizeof(special));
    words[3+copies+moves]=result;
}
u32 read_handle(unsigned attr){
    Handle handles[8]={0};
    SfOutHandleAttrs attrs={0};
    attrs.attr0=attr==1?SfOutHandleAttr_HipcCopy:SfOutHandleAttr_HipcMove;
    assert(tipcParseResponse(0,NULL,0,NULL,attrs,handles)==0);
    return handles[0];
}
"""
with tempfile.TemporaryDirectory(prefix="encore-ipc-chain-") as tmp:
    d=Path(tmp);cpp=d/"chain.cpp";c=d/"reader.c";obj=d/"reader.o";exe=d/"chain"
    cpp.write_text(base+"\n"+destructor+"\n"+writer+"\n"+main);c.write_text(reader)
    for cc,cxx in (("gcc","g++"),("clang","clang++")):
        assert shutil.which(cc) and shutil.which(cxx)
        for opt in ("-O0","-O2"):
            flags=[opt,"-g","-fsanitize=undefined","-fno-sanitize-recover=all"]
            subprocess.run([cc,"-std=gnu11",*flags,"-I"+str(lib),"-c",str(c),"-o",str(obj)],check=True,timeout=60)
            subprocess.run([cxx,"-std=c++20",*flags,"-Wall","-Wextra","-Werror","-I"+str(root),str(cpp),str(obj),"-o",str(exe)],check=True,timeout=60)
            print(cxx,opt,flush=True)
            subprocess.run([str(exe)],check=True,timeout=20)
