// GPL-3.0-or-later: execute the exact selected KeplerCompute exec-upload
// C++ case and native retirement method extracted from shipping vendor.
#include <cassert>
#include <cstddef>
#include <cstdint>
#include <vector>

using u32 = std::uint32_t;
#define KEPLER_COMPUTE_REG_INDEX(name) 1
namespace Tegra::Engines {
struct KeplerCompute {
    using GPUVAddr = std::uint64_t;
    struct UploadInfo {
        GPUVAddr upload_address;
        GPUVAddr exec_address;
        u32 copy_size;
        bool was_dirty;
    };
__PRODUCTION_MAX_UPLOADS__
    std::vector<UploadInfo> uploads;
    GPUVAddr upload_address{};
    bool upload_dirty{};
    struct {
        struct { bool linear{}; } exec_upload;
    } regs{};
    struct UploadState {
        unsigned executed{};
        GPUVAddr ExecTargetAddress() const { return 0x400000; }
        u32 GetUploadSize() const { return 64; }
        void ProcessExec(bool) { ++executed; }
    } upload_state{};
__PRODUCTION_RETIRE_METHOD__
    void RunExec() {
        switch (1) {
__PRODUCTION_UPLOAD_CASE__
        default: break;
        }
    }
};
}
int main() {
    Tegra::Engines::KeplerCompute compute;
    for (unsigned i = 0; i < 50000; ++i) {
        compute.upload_address = 0x10000 + i;
        compute.RunExec();
        assert(compute.uploads.size() <= compute.MaxPendingUploads);
        assert(compute.uploads.back().upload_address == 0x10000 + i);
    }
    assert(compute.uploads.size() > 0);
    const auto uploads_executed = compute.upload_state.executed;
    compute.RetireNativeUploads();
    assert(compute.uploads.empty());
    assert(compute.upload_state.executed == uploads_executed);
    compute.RunExec();
    assert(compute.uploads.size() == 1);
    compute.RetireNativeUploads();
    assert(compute.uploads.empty());
    return 0;
}
