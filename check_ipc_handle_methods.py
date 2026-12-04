#!/usr/bin/env python3
"""Execute pinned Syncpt/GPU service methods with simulated IPC/reference ownership.
This is a method-level test, NOT a kernel transport or firmware conformance test."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

root = Path(sys.argv[1]).resolve() / "encore-active/eden/src"
service = root / "core/hle/service/am/service"
gpu = (service / "gpu_session.cpp").read_text()
gsv = (service / "graphics_supervisor.cpp").read_text()

def section(source, begin, end):
    assert source.count(begin) == 1, begin
    start = source.index(begin)
    return source[start:source.index(end, start)]

slot = section(gsv, "void GetSlotEvent(HLERequestContext& ctx) {",
               "void RequestSlotEvent(HLERequestContext& ctx) {")
notify = section(gpu, "void IGpuSession::GetNotificationEvent(",
                 "std::shared_ptr<Nvidia::Devices::nvhost_as_gpu>\nIGpuSession::ResolveOpenedAddressSpace(")
worker = section(gpu, "void IGpuSession::AcquireWorker(",
                 "void IGpuSession::GetNotificationRange(")
fixture = r"""
#include <array>
#include <cassert>
#include <cstdint>
#include <iostream>
#include <memory>
#include <mutex>
#include <new>
#include "core/hle/service/am/service/gpu_session_protocol.h"
using u32 = std::uint32_t;
struct Result { u32 raw; bool IsSuccess() const { return raw == 0; } };
constexpr Result ResultSuccess{0};
namespace Kernel {
constexpr Result ResultInvalidCombination{1}, ResultInvalidArgument{2},
                 ResultOutOfResource{3}, ResultInvalidState{4};
struct Ref {
    unsigned refs{1};
    bool fail_open{};
    bool Open(int&) {
        if (fail_open || !refs) return false;
        ++refs;
        return true;
    }
    void Close(int&) { assert(refs); --refs; }
};
struct KReadableEvent : Ref {};
struct KClientSession : Ref {};
struct KEvent {
    KReadableEvent readable;
    KReadableEvent& GetReadableEvent() { return readable; }
};
}
struct HLERequestContext {
    explicit HLERequestContext(std::array<u32,3> p) : packet(p) {}
    std::array<u32,3> packet;
    bool fail_queue{};
    unsigned words{}, copies{}, moves{};
    u32 result{999};
    Kernel::Ref* queued{};
    const u32* CommandBuffer() const { return packet.data(); }
    void AddMoveObject(Kernel::Ref* p) {
        assert(p && p->refs && !queued);
        if (fail_queue) throw std::bad_alloc{};
        queued = p;
    }
    void AddCopyObject(Kernel::Ref* p) {
        assert(p && p->refs && !queued);
        if (fail_queue) throw std::bad_alloc{};
        queued = p;
    }
    Kernel::Ref* Take() {
        assert(result == 0 && words == 2 && moves == 1 && copies == 0 && queued);
        auto* p = queued;
        queued = nullptr;
        return p;
    }
    void Error(Result r) const {
        assert(result == r.raw && words == 2 && !copies && !moves && !queued);
    }
};
namespace IPC {
struct ResponseBuilder {
    HLERequestContext& ctx;
    ResponseBuilder(HLERequestContext& c, unsigned w, unsigned cp=0, unsigned mv=0)
        : ctx(c) { ctx.words=w; ctx.copies=cp; ctx.moves=mv; }
    void Push(u32 value) { ctx.result=value; }
};
}
struct MockSystem {
    int k{};
    bool fail_create{};
    unsigned created{};
    std::array<Kernel::KClientSession,8> pool{};
    int& Kernel() { return k; }
};
struct SyncFixture {
    MockSystem system;
    unsigned m_configured_slots{4};
    bool oom{};
    std::array<Kernel::KEvent,4> events{};
    Kernel::KEvent* EventFor(u32 slot) {
        return !oom && slot < m_configured_slots ? &events[slot] : nullptr;
    }
    __SLOT__
};
namespace Service::AM {
namespace GP=GpuSessionProtocol;
struct EventContext {
    bool oom{};
    unsigned count{};
    std::array<Kernel::KEvent,GP::MaxNotificationEvents> pool{};
    Kernel::KEvent* CreateEvent(const char*) {
        if (oom) throw std::bad_alloc{};
        return &pool.at(count++);
    }
};
struct SharedState {
    std::mutex mutex;
    std::array<Kernel::KEvent*,GP::MaxNotificationEvents> events{};
    EventContext event_context;
};
Result CreateWorkerKernelSession(MockSystem& system, HLERequestContext&,
                                 const std::shared_ptr<int>& handler,
                                 Kernel::KClientSession** out) {
    assert(handler);
    if (system.fail_create) return Kernel::ResultOutOfResource;
    *out = &system.pool.at(system.created++);
    assert((*out)->refs==1);
    return ResultSuccess;
}
struct IGpuSession {
    MockSystem system;
    int kernel{};
    std::mutex m_lock;
    unsigned m_protocol_version{2};
    Kernel::KClientSession* m_legacy_worker{};
    std::shared_ptr<int> m_worker;
    std::shared_ptr<SharedState> m_shared=std::make_shared<SharedState>();
    void AcquireWorker(HLERequestContext&);
    void GetNotificationEvent(HLERequestContext&);
};
__NOTIFY__
__WORKER__
}
int main() {
    {
        SyncFixture s;
        HLERequestContext bad({0x26,1,4});
        s.GetSlotEvent(bad);
        bad.Error(Kernel::ResultInvalidArgument);
        HLERequestContext req({0x26,1,1});
        s.oom=true;
        s.GetSlotEvent(req);
        req.Error(Kernel::ResultOutOfResource);
        s.oom=false;
        auto& e=s.events[1].readable;
        e.fail_open=true;
        s.GetSlotEvent(req);
        req.Error(Kernel::ResultInvalidState);
        assert(e.refs==1);
        e.fail_open=false;
        req.fail_queue=true;
        s.GetSlotEvent(req);
        req.Error(Kernel::ResultOutOfResource);
        assert(e.refs==1);
        req.fail_queue=false;
        s.GetSlotEvent(req);
        auto* a=req.Take();
        s.GetSlotEvent(req);
        auto* b=req.Take();
        assert(a==&e && b==a && e.refs==3);
        a->Close(s.system.k); b->Close(s.system.k);
        assert(e.refs==1);
        std::cout << "SYNCPT22_METHOD_PASS repeated_transfer owner_retained open_failure queue_rollback\n";
    }
    using Service::AM::IGpuSession;
    {
        IGpuSession s;
        HLERequestContext bad({0x1c,1,64});
        s.GetNotificationEvent(bad);
        bad.Error(Kernel::ResultInvalidCombination);
        auto& factory=s.m_shared->event_context;
        HLERequestContext req({0x1c,1,3});
        factory.oom=true;
        s.GetNotificationEvent(req);
        req.Error(Kernel::ResultOutOfResource);
        assert(!s.m_shared->events[3]);
        factory.oom=false;
        factory.pool[0].readable.fail_open=true;
        s.GetNotificationEvent(req);
        req.Error(Kernel::ResultInvalidState);
        auto& e=s.m_shared->events[3]->readable;
        assert(e.refs==1);
        e.fail_open=false;
        req.fail_queue=true;
        s.GetNotificationEvent(req);
        req.Error(Kernel::ResultOutOfResource);
        assert(e.refs==1);
        req.fail_queue=false;
        s.GetNotificationEvent(req);
        auto* a=req.Take();
        s.GetNotificationEvent(req);
        auto* b=req.Take();
        assert(a==&e && b==a && e.refs==3 && factory.count==1);
        a->Close(s.kernel); b->Close(s.kernel);
        assert(e.refs==1);
        HLERequestContext other({0x1c,1,4});
        s.GetNotificationEvent(other);
        auto* c=other.Take();
        assert(c!=a);
        c->Close(s.kernel);
        assert(c->refs==1);
        std::cout << "GPU12_METHOD_PASS same_slot distinct_slot owner_retained allocation_failure open_failure queue_rollback\n";
    }
    {
        IGpuSession s;
        Kernel::KClientSession legacy;
        HLERequestContext bad({0x26,1,0});
        s.AcquireWorker(bad);
        bad.Error(Kernel::ResultInvalidCombination);
        HLERequestContext req({0x26,0,0});
        s.AcquireWorker(req);
        req.Error(Kernel::ResultInvalidState);
        s.m_legacy_worker=&legacy;
        legacy.fail_open=true;
        s.AcquireWorker(req);
        req.Error(Kernel::ResultInvalidState);
        assert(legacy.refs==1);
        legacy.fail_open=false;
        req.fail_queue=true;
        s.AcquireWorker(req);
        req.Error(Kernel::ResultOutOfResource);
        assert(legacy.refs==1);
        req.fail_queue=false;
        s.AcquireWorker(req);
        auto* a=req.Take();
        s.AcquireWorker(req);
        auto* b=req.Take();
        assert(a==&legacy && a==b && legacy.refs==3);
        a->Close(s.kernel); b->Close(s.kernel);
        assert(legacy.refs==1);
        std::cout << "GPU22_V2_METHOD_PASS repeated_transfer owner_retained open_failure queue_rollback\n";
        s.m_protocol_version=4;
        s.AcquireWorker(req);
        req.Error(Kernel::ResultInvalidState);
        s.m_worker=std::make_shared<int>(1);
        s.system.fail_create=true;
        s.AcquireWorker(req);
        req.Error(Kernel::ResultOutOfResource);
        assert(s.system.created==0);
        s.system.fail_create=false;
        req.fail_queue=true;
        s.AcquireWorker(req);
        req.Error(Kernel::ResultOutOfResource);
        assert(s.system.created==1 && s.system.pool[0].refs==0);
        req.fail_queue=false;
        s.AcquireWorker(req);
        auto* c=req.Take();
        s.AcquireWorker(req);
        auto* d=req.Take();
        assert(c!=d && c->refs==1 && d->refs==1);
        c->Close(s.kernel); d->Close(s.kernel);
        assert(c->refs==0 && d->refs==0 && s.m_worker && legacy.refs==1);
        std::cout << "GPU22_V4_METHOD_PASS separate_session creation_failure queue_rollback transfer_release\n";
    }
}
""".replace("__SLOT__", slot).replace("__NOTIFY__", notify).replace("__WORKER__", worker)
with tempfile.TemporaryDirectory(prefix="encore-handle-methods-") as tmp:
    source=Path(tmp)/"test.cpp"
    source.write_text(fixture)
    for cc in ("g++","clang++"):
        compiler=shutil.which(cc)
        assert compiler, cc
        for opt in ("-O0","-O2"):
            exe=Path(tmp)/"test"
            subprocess.run([compiler,"-std=c++20",opt,"-Wall","-Wextra","-Werror",
                            "-fsanitize=undefined","-fno-sanitize-recover=all",
                            "-I"+str(root),str(source),"-o",str(exe)],check=True,timeout=60)
            print(cc,opt,flush=True)
            subprocess.run([str(exe)],check=True,timeout=20)
