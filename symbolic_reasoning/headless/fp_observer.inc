// Observational hooks for the local KLEE 3.0 build. The analyzed IR is unchanged.
#include "llvm/IR/DebugInfoMetadata.h"
#include "llvm/Support/Path.h"
#include "klee/Expr/Assignment.h"

namespace {
using namespace klee;
struct SourceBranch {
  std::string site;
  unsigned occurrence = 0;
  bool taken = false;
  std::vector<ref<Expr>> background;
  std::vector<ref<Expr>> added;
};
struct BranchHistory {
  std::map<std::string, unsigned> visits;
  std::vector<SourceBranch> groups;
  std::vector<std::string> path;
  std::map<unsigned, std::pair<unsigned, ref<Expr>>> outputs;
};
std::map<unsigned, BranchHistory> histories;

void srhOutput(const ExecutionState &state, const std::vector<ref<Expr>> &args) {
  if (args.size() != 3) return;
  auto *slot = dyn_cast<ConstantExpr>(args[0]);
  auto *width = dyn_cast<ConstantExpr>(args[1]);
  if (!slot || !width || width->getZExtValue() > 8 || args[2]->getWidth() != 64) return;
  histories[state.getID()].outputs[slot->getZExtValue()] = {width->getZExtValue(), args[2]};
}

void srhTestOutputs(const ExecutionState &state, const std::vector<const Array*> &arrays,
                    std::vector<std::vector<unsigned char>> &values,
                    std::vector<std::pair<std::string, std::vector<unsigned char>>> &result) {
  auto it = histories.find(state.getID());
  if (it == histories.end() || it->second.outputs.empty()) return;
  Assignment witness(arrays, values, true);
  for (const auto &slot : it->second.outputs) {
    ref<Expr> evaluated = witness.evaluate(slot.second.second);
    auto *constant = dyn_cast<ConstantExpr>(evaluated);
    if (!constant) continue;
    std::vector<unsigned char> bytes(slot.second.first);
    uint64_t bits = constant->getZExtValue();
    for (auto &byte : bytes) { byte = bits & 255; bits >>= 8; }
    result.emplace_back("srh_model_output_" + std::to_string(slot.first), bytes);
  }
}

bool sourceLocation(const llvm::Instruction *instruction) {
  if (!instruction || !instruction->getDebugLoc()) return false;
  return llvm::sys::path::filename(instruction->getDebugLoc()->getFilename()) == "source.c";
}

SourceBranch srhSite(const ExecutionState &state, const llvm::BranchInst *branch) {
  SourceBranch site;
  auto *inst = llvm::dyn_cast<llvm::Instruction>(branch->getCondition());
  if (!sourceLocation(inst)) return site;
  std::string predicate;
  if (auto *cmp = llvm::dyn_cast<llvm::CmpInst>(inst))
    predicate = cmp->getPredicateName(cmp->getPredicate()).str();
  else if (auto *call = llvm::dyn_cast<llvm::CallInst>(inst)) {
    auto *fn = call->getCalledFunction();
    if (!fn || !fn->getName().startswith("srh_fp_fcmp_")) return site;
    predicate = fn->getName().drop_front(12).split('_').first.str();
  } else return site;
  std::string callers;
  for (const auto &frame : state.stack) {
    if (!frame.caller || !sourceLocation(frame.caller->inst)) continue;
    auto &loc = frame.caller->inst->getDebugLoc();
    if (!callers.empty()) callers += "/";
    callers += std::to_string(loc.getLine()) + ":" + std::to_string(loc.getCol());
  }
  auto &loc = inst->getDebugLoc();
  site.site = inst->getFunction()->getName().str() + "\t" + std::to_string(loc.getLine()) +
              "\t" + std::to_string(loc.getCol()) + "\t" + predicate + "\t" + callers;
  site.occurrence = ++histories[state.getID()].visits[site.site];
  return site;
}

void srhRecord(ExecutionState *after, const ConstraintSet &before, SourceBranch site, bool taken) {
  if (!after || site.site.empty()) return;
  histories[after->getID()].path.push_back(site.site + "\t" +
      std::to_string(site.occurrence) + "\t" + (taken ? "1" : "0"));
  if (before.size() >= after->constraints.size()) return;
  auto it = after->constraints.begin();
  for (const auto &old : before) {
    if (old.get() != it->get()) return; // No attribution across a constraint rewrite.
    ++it;
  }
  site.added.assign(it, after->constraints.end());
  site.background.assign(before.begin(), before.end());
  site.taken = taken;
  histories[after->getID()].groups.push_back(std::move(site));
}

void srhPrint(const ExecutionState &state, llvm::raw_ostream &out) {
  auto hist = histories.find(state.getID());
  if (hist == histories.end()) return;
  for (const auto &site : hist->second.path) out << "; srh-path-v1\t" << site << "\n";
  if (hist->second.groups.empty()) return;
  // Check the exact order of the terms that KLEE prints in its single assertion.
  ref<Expr> assertion = ConstantExpr::alloc(1, Expr::Bool);
  for (const auto &term : state.constraints) assertion = AndExpr::create(assertion, term);
  std::vector<ref<Expr>> pending{assertion};
  std::map<const Expr *, unsigned> positions;
  auto expected = state.constraints.begin();
  unsigned index = 0;
  while (!pending.empty()) {
    auto term = pending.back();
    pending.pop_back();
    if (term->getKind() == Expr::And) {
      pending.push_back(term->getKid(1));
      pending.push_back(term->getKid(0));
    } else {
      if (expected == state.constraints.end() || expected->get() != term.get() ||
          positions.count(term.get())) return;
      positions[term.get()] = ++index;
      ++expected;
    }
  }
  if (expected != state.constraints.end()) return;
  for (const auto &group : hist->second.groups) {
    // KLEE can simplify a new branch under earlier constraints. Only use the
    // source predicate while that supporting prefix is still present.
    auto current = state.constraints.begin();
    bool intact = true;
    for (const auto &term : group.background) {
      if (current == state.constraints.end() || current->get() != term.get()) {
        intact = false;
        break;
      }
      ++current;
    }
    if (!intact) continue;
    std::string indices;
    for (const auto &term : group.added) {
      auto pos = positions.find(term.get());
      if (pos == positions.end()) { indices.clear(); break; }
      if (!indices.empty()) indices += ",";
      indices += std::to_string(pos->second);
    }
    if (!indices.empty())
      out << "; srh-branch-v1\t" << index << "\t" << indices << "\t" << group.site
          << "\t" << group.occurrence << "\t" << unsigned(group.taken) << "\n";
  }
}
} // namespace

void srhCopyOrigins(unsigned from, unsigned to) {
  auto history = histories.find(from);
  if (history != histories.end()) histories[to] = history->second;
}
void srhEraseOrigins(unsigned id) { histories.erase(id); }

