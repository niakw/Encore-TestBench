// GPL-3.0-or-later: compile the shipping guest A64 fatal-callsite decoder.
// No commercial code, no generated paraphrase of production semantics.
#include <array>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include "core/hle/kernel/guest_a64_callsite.h"

using Eden::GuestA64::BranchKind;
using Eden::GuestA64::Decode;
using Eden::GuestA64::DirectCallTarget;
using Eden::GuestA64::Name;
struct Case {
    std::uint32_t instruction;
    BranchKind kind;
    std::uint8_t rn;
};
constexpr std::array<Case, 11> cases{{
    {0xd63f0000U, BranchKind::CallRegister, 0},    // BLR X0
    {0xd63f0080U, BranchKind::CallRegister, 4},    // BLR X4: PC=4 can follow
    {0xd63f0100U, BranchKind::CallRegister, 8},    // BLR X8
    {0xd63f03c0U, BranchKind::CallRegister, 30},   // BLR X30
    {0xd61f0200U, BranchKind::BranchRegister, 16}, // BR X16
    {0xd61f03c0U, BranchKind::BranchRegister, 30}, // BR X30
    {0xd65f03c0U, BranchKind::ReturnRegister, 30},// RET X30
    {0xd65f0020U, BranchKind::ReturnRegister, 1}, // RET X1
    {0x94000001U, BranchKind::DirectCall, 0xff},  // BL immediate
    {0xd73f0a00U, BranchKind::Other, 0xff},       // Authenticated branch: not plain BLR
    {0x54000000U, BranchKind::Other, 0xff},       // Conditional branch
}};
static_assert(Decode(0xd63f0080U).kind == BranchKind::CallRegister);
static_assert(Decode(0xd63f0080U).source_register == 4);
static_assert(Decode(0xd65f03c0U).source_register == 30);
static_assert(Decode(0xd73f0a00U).kind == BranchKind::Other);
// The PC=4 MKW receipt observed a BL at LR-4, but the prior diagnostic
// printed fault_pc as "target" without decoding its 26-bit displacement.
// This tests the real maintained guest A64 decoder at the observed LR-4.
constexpr std::uint64_t callsite_pc = 0x8514dea0ULL;
static_assert(DirectCallTarget(0x94000000U, callsite_pc) == callsite_pc);
static_assert(DirectCallTarget(0x94000001U, callsite_pc) == callsite_pc + 4);
static_assert(DirectCallTarget(0x97ffffffU, callsite_pc) == callsite_pc - 4);
static_assert(DirectCallTarget(0x95ffffffU, callsite_pc) == callsite_pc + 0x7fffffcULL);
static_assert(DirectCallTarget(0x96000000U, callsite_pc) == callsite_pc - 0x8000000ULL);
// None of the representable direct branches at this LR can jump to PC=4.
static_assert(DirectCallTarget(0x96000000U, callsite_pc) > 0x4);
static_assert(DirectCallTarget(0x95ffffffU, callsite_pc) != 0x4);
int main() {
    for (const auto& test : cases) {
        const auto actual = Decode(test.instruction);
        assert(actual.kind == test.kind);
        assert(actual.source_register == test.rn);
    }
    assert(Name(BranchKind::CallRegister)[0] == 'b');
    assert(Name(BranchKind::Other)[0] == 'o');
    std::puts("MKW_REAL_A64_CALLSITE_DECODER_PASS base_br_blr_ret=1 register_index=1 unknown_auth_branch=1 direct_bl_signed_target=1");
}
