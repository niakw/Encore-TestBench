// GPL-3.0-or-later. Host-compile the actual selected FC27 Phi invariant owner.
#include <algorithm>
#include <cassert>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <ranges>
#include <vector>
using u32 = std::uint32_t;
namespace boost::container {
template<class T, std::size_t N> using small_vector = std::vector<T>;
}
namespace IR {
enum class Type { U32 };
enum class Opcode {
    Phi, UndefU32, Identity, ConditionRef, BitwiseOr32, BitwiseXor32, IAdd32,
    BitwiseAnd32, IMul32, ISub32, ShiftLeftLogical32,
    ShiftRightLogical32, ShiftRightArithmetic32, SelectU32,
    UMin32, UMax32, SMin32, SMax32,
    BitFieldInsert, BitFieldUExtract, BitFieldSExtract
};
struct Inst;
struct Value {
    const Inst* inst{};
    u32 immediate{};
    bool literal{};
    static Value From(const Inst& i) { return Value{&i, 0, false}; }
    static Value Constant(u32 x) { return Value{nullptr, x, true}; }
    const Inst* TryInstRecursive() const { return literal ? nullptr : inst; }
    bool IsImmediate() const { return literal; }
    IR::Type Type() const { return IR::Type::U32; }
    u32 U32() const { assert(literal); return immediate; }
    Value Resolve() const { return *this; }
    bool operator==(const Value& rhs) const {
        return literal == rhs.literal &&
               (literal ? immediate == rhs.immediate : inst == rhs.inst);
    }
};
struct Inst {
    Opcode opcode{};
    std::vector<Value> args{};
    Opcode GetOpcode() const { return opcode; }
    Value Arg(std::size_t i) const { return args.at(i); }
    std::size_t NumArgs() const { return args.size(); }
};
}
__PRODUCTION_PHI_BACKEDGE__

int main() {
    using namespace IR;
    Inst phi{Opcode::Phi, {}};
    const Value self = Value::From(phi);
    const Value zero = Value::Constant(0);
    const Value one = Value::Constant(1);
    const Value all = Value::Constant(~u32{0});
    auto witness = [&](Opcode op, Value lhs, Value rhs, bool expected) {
        Inst expression{op, {lhs, rhs}};
        return IsUnchangedPhiBackedge(Value::From(expression), &phi) == expected;
    };
    bool valid = IsUnchangedPhiBackedge(self, &phi);
    valid &= witness(Opcode::Identity, self, zero, true);
    valid &= witness(Opcode::ConditionRef, self, zero, true);
    valid &= witness(Opcode::BitwiseOr32, self, zero, true);
    valid &= witness(Opcode::BitwiseXor32, zero, self, true);
    valid &= witness(Opcode::IAdd32, zero, self, true);
    valid &= witness(Opcode::BitwiseAnd32, self, all, true);
    // Exact idempotent loop-carried expressions, not first-arm fallback.
    valid &= witness(Opcode::BitwiseAnd32, self, self, true);
    valid &= witness(Opcode::BitwiseOr32, self, self, true);
    valid &= witness(Opcode::UMin32, self, self, true);
    valid &= witness(Opcode::UMax32, self, self, true);
    valid &= witness(Opcode::SMin32, self, self, true);
    valid &= witness(Opcode::SMax32, self, self, true);
    valid &= witness(Opcode::IMul32, one, self, true);
    valid &= witness(Opcode::ISub32, self, zero, true);
    valid &= witness(Opcode::ShiftLeftLogical32, self, zero, true);
    valid &= witness(Opcode::ShiftRightLogical32, self, zero, true);
    valid &= witness(Opcode::ShiftRightArithmetic32, self, zero, true);
    valid &= witness(Opcode::BitwiseOr32, self, one, false);
    valid &= witness(Opcode::BitwiseXor32, one, self, false);
    valid &= witness(Opcode::IAdd32, self, one, false);
    valid &= witness(Opcode::BitwiseAnd32, self, zero, false);
    valid &= witness(Opcode::IMul32, self, zero, false);
    valid &= witness(Opcode::ISub32, zero, self, false);
    valid &= witness(Opcode::ShiftLeftLogical32, self, one, false);
    valid &= witness(Opcode::ShiftRightLogical32, self, one, false);
    valid &= witness(Opcode::ShiftRightArithmetic32, self, one, false);
    Inst unrelated{Opcode::Phi, {zero}};
    valid &= !IsUnchangedPhiBackedge(Value::From(unrelated), &phi);
    valid &= witness(Opcode::BitwiseAnd32, self, Value::From(unrelated), false);
    valid &= witness(Opcode::BitwiseOr32, Value::From(unrelated), self, false);
    valid &= witness(Opcode::UMin32, self, Value::From(unrelated), false);
    valid &= witness(Opcode::UMax32, self, Value::From(unrelated), false);
    valid &= witness(Opcode::SMin32, self, Value::From(unrelated), false);
    valid &= witness(Opcode::SMax32, self, Value::From(unrelated), false);
    // Exact neutral min/max bounds preserve the loop-carried word on either
    // side. The opposite extreme and any other immediate are NOT neutral.
    const Value smin_bound = Value::Constant(0x7FFFFFFFU);
    const Value smax_bound = Value::Constant(0x80000000U);
    valid &= witness(Opcode::UMin32, self, all, true);
    valid &= witness(Opcode::UMin32, all, self, true);
    valid &= witness(Opcode::UMax32, self, zero, true);
    valid &= witness(Opcode::UMax32, zero, self, true);
    valid &= witness(Opcode::SMin32, self, smin_bound, true);
    valid &= witness(Opcode::SMin32, smin_bound, self, true);
    valid &= witness(Opcode::SMax32, self, smax_bound, true);
    valid &= witness(Opcode::SMax32, smax_bound, self, true);
    valid &= witness(Opcode::UMin32, self, zero, false);
    valid &= witness(Opcode::UMax32, self, all, false);
    valid &= witness(Opcode::SMin32, self, smax_bound, false);
    valid &= witness(Opcode::SMax32, self, smin_bound, false);
    valid &= witness(Opcode::UMin32, Value::From(unrelated), all, false);
    valid &= witness(Opcode::SMax32, Value::From(unrelated), smax_bound, false);
    // Bitfield identities in the active shader owner: no insertion or a
    // full-width extraction must preserve the loop-carried CBUF word.
    // These are NOT permission to choose a different source or a partial
    // field. The inserted data may be an unrelated Phi without affecting
    // an empty bitfield.
    const auto insert_field = [&](Value base, Value inserted, Value offset,
                                  Value count, bool expected) {
        Inst expression{Opcode::BitFieldInsert, {base, inserted, offset, count}};
        return IsUnchangedPhiBackedge(Value::From(expression), &phi) == expected;
    };
    const Value byte = Value::Constant(8);
    const Value word = Value::Constant(32);
    Inst variable_count{Opcode::Identity, {one}};
    valid &= insert_field(self, Value::From(unrelated), byte, zero, true);
    valid &= insert_field(self, Value::From(unrelated), word, one, true);
    valid &= insert_field(self, Value::From(unrelated), byte, one, false);
    valid &= insert_field(Value::From(unrelated), self, byte, zero, false);
    valid &= insert_field(self, Value::From(unrelated), byte,
                          Value::From(variable_count), false);
    // Writing the whole 32-bit word at offset zero yields the inserted
    // operand; a 31-bit field or any non-zero offset is not an identity.
    valid &= insert_field(Value::From(unrelated), self, zero, word, true);
    valid &= insert_field(self, Value::From(unrelated), zero, word, false);
    valid &= insert_field(self, self, zero, Value::Constant(31), false);
    const auto extract_field = [&](Opcode op, Value base, Value offset,
                                   Value count, bool expected) {
        Inst expression{op, {base, offset, count}};
        return IsUnchangedPhiBackedge(Value::From(expression), &phi) == expected;
    };
    valid &= extract_field(Opcode::BitFieldUExtract, self, zero, word, true);
    valid &= extract_field(Opcode::BitFieldSExtract, self, zero, word, true);
    valid &= extract_field(Opcode::BitFieldUExtract, self, one, word, false);
    valid &= extract_field(Opcode::BitFieldSExtract, self, zero,
                           Value::Constant(31), false);
    valid &= extract_field(Opcode::BitFieldUExtract, Value::From(unrelated),
                           zero, word, false);
    valid &= extract_field(Opcode::BitFieldUExtract, self, zero,
                           Value::From(variable_count), false);
    Inst identity_insert{Opcode::BitFieldInsert,
                          {self, Value::From(unrelated), byte, zero}};
    Inst identity_extract{Opcode::BitFieldUExtract,
                           {Value::From(identity_insert), zero, word}};
    valid &= IsUnchangedPhiBackedge(Value::From(identity_extract), &phi);
    // Regression: a branch-identical select is mathematically the same
    // loop value; a changing arm or a common non-Phi arm is NOT.
    Inst condition{Opcode::ConditionRef,{zero}};
    Inst same{Opcode::SelectU32,
              {Value::From(condition), self, self}};
    valid &= IsUnchangedPhiBackedge(Value::From(same), &phi);
    Inst nested{Opcode::BitwiseAnd32,{Value::From(same), all}};
    valid &= IsUnchangedPhiBackedge(Value::From(nested), &phi);
    // Two DIFFERENT SSA wrappers of the same Phi must not manufacture a
    // cycle. Previous pointer-identity-only Select handling rejected both.
    Inst phi_identity{Opcode::Identity,{self}};
    Inst phi_condition{Opcode::ConditionRef,{self}};
    Inst repeated_alias_and{Opcode::BitwiseAnd32,
        {Value::From(phi_identity), Value::From(phi_condition)}};
    Inst repeated_alias_or{Opcode::BitwiseOr32,
        {Value::From(phi_identity), Value::From(phi_condition)}};
    Inst repeated_alias_min{Opcode::SMin32,
        {Value::From(phi_condition), Value::From(phi_identity)}};
    valid &= IsUnchangedPhiBackedge(Value::From(repeated_alias_and), &phi);
    valid &= IsUnchangedPhiBackedge(Value::From(repeated_alias_or), &phi);
    valid &= IsUnchangedPhiBackedge(Value::From(repeated_alias_min), &phi);
    Inst branch_aliases{Opcode::SelectU32,
                        {Value::From(condition),Value::From(phi_identity),
                         Value::From(phi_condition)}};
    valid &= IsUnchangedPhiBackedge(Value::From(branch_aliases), &phi);
    Inst alias_neutral{Opcode::BitwiseAnd32,{Value::From(branch_aliases), all}};
    valid &= IsUnchangedPhiBackedge(Value::From(alias_neutral), &phi);
    Inst other_identity{Opcode::Identity,{Value::From(unrelated)}};
    Inst changed_alias{Opcode::SelectU32,
                       {Value::From(condition),Value::From(phi_identity),
                        Value::From(other_identity)}};
    valid &= !IsUnchangedPhiBackedge(Value::From(changed_alias), &phi);
    Inst actual_change{Opcode::BitwiseOr32,{self,one}};
    Inst changed_arith{Opcode::SelectU32,
                       {Value::From(condition),Value::From(phi_condition),
                        Value::From(actual_change)}};
    valid &= !IsUnchangedPhiBackedge(Value::From(changed_arith), &phi);
    Inst alias_cycle_branch{Opcode::Identity,{}};
    alias_cycle_branch.args={Value::From(alias_cycle_branch)};
    Inst cycle_alias{Opcode::SelectU32,
                     {Value::From(condition),Value::From(phi_identity),
                      Value::From(alias_cycle_branch)}};
    valid &= !IsUnchangedPhiBackedge(Value::From(cycle_alias), &phi);
    Inst changing{Opcode::SelectU32,
                  {Value::From(condition), self, Value::From(unrelated)}};
    valid &= !IsUnchangedPhiBackedge(Value::From(changing), &phi);
    Inst other{Opcode::SelectU32,
               {Value::From(condition), Value::From(unrelated), Value::From(unrelated)}};
    valid &= !IsUnchangedPhiBackedge(Value::From(other), &phi);
    Inst cycle{Opcode::Identity, {}};
    cycle.args.push_back(Value::From(cycle));
    valid &= !IsUnchangedPhiBackedge(Value::From(cycle), &phi);
    // Compile the actual production fixed-point helper extracted by bench.py,
    // rather than a copied oracle. Both arms are direct IR references:
    // a CBUF-derived initial mask and one loop-carried masked update.
    Inst raw{Opcode::Identity, {}};
    const auto fixedpoint = [&](Opcode op, u32 initial_mask, u32 back_mask, bool expected) {
        Inst seed{op,{Value::From(raw),Value::Constant(initial_mask)}};
        Inst loop{Opcode::Phi,{}};
        Inst backedge{op,{Value::From(loop),Value::Constant(back_mask)}};
        loop.args={Value::From(seed),Value::From(backedge)};
        return IsIdempotentMaskedPhiBackedge(Value::From(backedge),&loop)==expected;
    };
    valid &= fixedpoint(Opcode::BitwiseAnd32,0xf0U,0xf0U,true);
    valid &= fixedpoint(Opcode::BitwiseAnd32,0x30U,0xf0U,true);
    valid &= fixedpoint(Opcode::BitwiseAnd32,0xffU,0xf0U,false);
    valid &= fixedpoint(Opcode::BitwiseOr32,0x10U,0x10U,true);
    valid &= fixedpoint(Opcode::BitwiseOr32,0x30U,0x10U,true);
    valid &= fixedpoint(Opcode::BitwiseOr32,0x08U,0x10U,false);
    // Same fixed-point proof through neutral SSA aliases on BOTH the
    // loop-carried update and the constrained initial word. The old
    // direct-Inst check rejected these cycles before comparing masks.
    const auto wrapped_fixedpoint = [&](Opcode op, u32 initial_mask, u32 back_mask, bool expected) {
        Inst seed{op,{Value::From(raw),Value::Constant(initial_mask)}};
        Inst seed_alias{Opcode::Identity,{Value::From(seed)}};
        Inst loop{Opcode::Phi,{}};
        Inst backedge{op,{Value::From(loop),Value::Constant(back_mask)}};
        Inst back_alias{Opcode::ConditionRef,{Value::From(backedge)}};
        loop.args={Value::From(seed_alias),Value::From(back_alias)};
        return IsIdempotentMaskedPhiBackedge(Value::From(back_alias),&loop)==expected;
    };
    valid &= wrapped_fixedpoint(Opcode::BitwiseAnd32,0x30U,0xf0U,true);
    valid &= wrapped_fixedpoint(Opcode::BitwiseAnd32,0xffU,0xf0U,false);
    valid &= wrapped_fixedpoint(Opcode::BitwiseOr32,0x30U,0x10U,true);
    valid &= wrapped_fixedpoint(Opcode::BitwiseOr32,0x08U,0x10U,false);
    // Induction over a seeded Select: both loop iterations and arbitrary
    // conditions must preserve the identical seed SSA expression.
    const auto seeded_select = [&](bool swapped, bool wrapped, bool different,
                                   bool dependent_seed, bool expected) {
        Inst raw_seed{Opcode::Identity,{Value::Constant(0x20U)}};
        Inst seed{Opcode::BitwiseAnd32,{Value::From(raw_seed),Value::Constant(0xf0U)}};
        Inst loop{Opcode::Phi,{}};
        Inst other_seed{Opcode::BitwiseAnd32,
                        {Value::From(raw_seed),Value::Constant(0x30U)}};
        Inst dependent{Opcode::BitwiseOr32,
                       {Value::From(loop),Value::Constant(0x10U)}};
        const Value seed_value = dependent_seed ? Value::From(dependent) : Value::From(seed);
        const Value other = different ? Value::From(other_seed) : seed_value;
        Inst select{Opcode::SelectU32,{Value::From(condition),
                     swapped ? other : Value::From(loop),
                     swapped ? Value::From(loop) : other}};
        Inst alias{Opcode::ConditionRef,{Value::From(select)}};
        loop.args={seed_value,wrapped ? Value::From(alias) : Value::From(select)};
        const auto result = IsSeedPreservingSelectPhiBackedge(
            wrapped ? Value::From(alias) : Value::From(select), &loop);
        return result == expected;
    };
    valid &= seeded_select(false,false,false,false,true);
    valid &= seeded_select(true,false,false,false,true);
    valid &= seeded_select(false,true,false,false,true);
    valid &= seeded_select(false,false,true,false,false);
    valid &= seeded_select(true,true,true,false,false);
    valid &= seeded_select(false,false,false,true,false);
    // A literal seed is safe; a non-identical branch is not.
    Inst literal_loop{Opcode::Phi,{}};
    Inst literal_select{Opcode::SelectU32,
                       {Value::From(condition),Value::From(literal_loop),zero}};
    literal_loop.args={zero,Value::From(literal_select)};
    valid &= IsSeedPreservingSelectPhiBackedge(Value::From(literal_select),&literal_loop);
    Inst wrong_select{Opcode::SelectU32,
                      {Value::From(condition),Value::From(literal_loop),one}};
    literal_loop.args={zero,Value::From(wrong_select)};
    valid &= !IsSeedPreservingSelectPhiBackedge(Value::From(wrong_select),&literal_loop);
    // Two alias chains beyond the 16-step provenance limit must not
    // become equivalent merely because both walkers return nullptr.
    // The entire seed graph is acyclic and independent of the loop.
    std::vector<Inst> deep_seeds, deep_others;
    deep_seeds.reserve(20);
    deep_others.reserve(20);
    Value deep_seed = Value::Constant(0x10U);
    Value deep_other = Value::Constant(0x20U);
    for (u32 depth = 0; depth < 18; ++depth) {
        deep_seeds.push_back(Inst{Opcode::Identity, {deep_seed}});
        deep_others.push_back(Inst{Opcode::Identity, {deep_other}});
        deep_seed = Value::From(deep_seeds.back());
        deep_other = Value::From(deep_others.back());
    }
    Inst deep_loop{Opcode::Phi,{}};
    Inst deep_select{Opcode::SelectU32,
                     {Value::From(condition),Value::From(deep_loop),deep_other}};
    deep_loop.args={deep_seed,Value::From(deep_select)};
    valid &= !IsSeedPreservingSelectPhiBackedge(Value::From(deep_select),&deep_loop);
    Inst deep_correct_loop{Opcode::Phi,{}};
    Inst deep_correct_select{Opcode::SelectU32,
                     {Value::From(condition),Value::From(deep_correct_loop),deep_seed}};
    deep_correct_loop.args={deep_seed,Value::From(deep_correct_select)};
    valid &= IsSeedPreservingSelectPhiBackedge(Value::From(deep_correct_select),
                                               &deep_correct_loop);
    Inst alias_cycle{Opcode::Identity,{}};
    alias_cycle.args={Value::From(alias_cycle)};
    Inst unrelated_loop{Opcode::Phi,{Value::Constant(0x10U),Value::From(alias_cycle)}};
    valid &= !IsIdempotentMaskedPhiBackedge(Value::From(alias_cycle),&unrelated_loop);
    // A real changing branch is not an alias even when one Select arm
    // happens to be the original Phi: it still needs a dynamic program.
    Inst changing_loop{Opcode::Phi,{}};
    Inst varying{Opcode::SelectU32,{Value::From(condition),
                  Value::From(changing_loop),Value::From(unrelated)}};
    Inst masked{Opcode::BitwiseAnd32,{Value::From(varying),Value::Constant(0xf0U)}};
    changing_loop.args={Value::Constant(0x30U),Value::From(masked)};
    valid &= !IsIdempotentMaskedPhiBackedge(Value::From(masked),&changing_loop);
    // Never "pass" a mutant due to a crash elsewhere: require this witness.
    if (!valid) {
        std::fprintf(stderr, "P0_FC27_PHI_INVARIANT_REGRESSION\n");
        return 17;
    }
    std::puts("FC27_PHI_INVARIANT_REAL_CPP_PASS");
    return 0;
}
