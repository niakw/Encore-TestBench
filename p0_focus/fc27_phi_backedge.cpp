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
    Phi, Identity, ConditionRef, BitwiseOr32, BitwiseXor32, IAdd32,
    BitwiseAnd32, IMul32, ISub32, ShiftLeftLogical32,
    ShiftRightLogical32, ShiftRightArithmetic32, SelectU32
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
    // Regression: a branch-identical select is mathematically the same
    // loop value; a changing arm or a common non-Phi arm is NOT.
    Inst condition{Opcode::ConditionRef,{zero}};
    Inst same{Opcode::SelectU32,
              {Value::From(condition), self, self}};
    valid &= IsUnchangedPhiBackedge(Value::From(same), &phi);
    Inst nested{Opcode::BitwiseAnd32,{Value::From(same), all}};
    valid &= IsUnchangedPhiBackedge(Value::From(nested), &phi);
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
    // Never "pass" a mutant due to a crash elsewhere: require this witness.
    if (!valid) {
        std::fprintf(stderr, "P0_FC27_PHI_INVARIANT_REGRESSION\n");
        return 17;
    }
    std::puts("FC27_PHI_INVARIANT_REAL_CPP_PASS");
    return 0;
}
