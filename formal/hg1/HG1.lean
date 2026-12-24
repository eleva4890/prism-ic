import Std

namespace HG1

inductive Phase where
  | clear | pending | frozen
  deriving DecidableEq, Repr

inductive Op where
  | approve | reject | revoke | freeze | work | reset | observe
  deriving DecidableEq, Repr

inductive Fact where
  | credential | bound | foreground | timely | ordered | unused | newBase
  | same | manual | scopeOK | anchor
  deriving DecidableEq, Repr

open Fact

/-- The only program shipped to Core. An absent cell rejects the operation. -/
structure Rule where
  src : Phase
  op : Op
  dst : Phase
  needs : List Fact
  deriving Repr

def voteChecks := [credential, bound, foreground, timely, ordered, unused, newBase]
def revokeChecks := [credential, bound, timely, ordered, unused]

def program : List Rule :=
  [⟨.clear, .approve, .pending, voteChecks⟩,
   ⟨.clear, .reject, .clear, voteChecks⟩,
   ⟨.pending, .revoke, .clear, revokeChecks⟩,
   ⟨.frozen, .revoke, .clear, revokeChecks⟩,
   ⟨.pending, .freeze, .frozen, [credential, same, manual, scopeOK]⟩,
   ⟨.frozen, .work, .frozen, [credential, same, anchor, scopeOK]⟩] ++
  [.clear, .pending, .frozen].flatMap fun p =>
    [⟨p, .reset, .clear, []⟩, ⟨p, .observe, p, []⟩]

def lookup (p : Phase) (op : Op) (f : Fact → Bool) : Option Phase :=
  match program.find? (fun r => r.src == p && r.op == op) with
  | none => none
  | some r => if r.needs.all f then some r.dst else none

def allowed (p : Phase) (op : Op) (f : Fact → Bool) : Bool :=
  match op with
  | .approve | .reject => p == .clear && voteChecks.all f
  | .revoke => p != .clear && revokeChecks.all f
  | .freeze => p == .pending && [credential, same, manual, scopeOK].all f
  | .work => p == .frozen && [credential, same, anchor, scopeOK].all f
  | .reset | .observe => true

def nextPhase (p : Phase) : Op → Phase
  | .approve => .pending
  | .freeze | .work => .frozen
  | .observe => p
  | _ => .clear

/-- All valuations, including impossible or malicious combinations of evidence. -/
theorem table_refines (p : Phase) (op : Op) (f : Fact → Bool) :
    lookup p op f = if allowed p op f then some (nextPhase p op) else none := by
  cases p <;> cases op <;> rfl

def ttl : Nat := 86400

/-- Identifiers abstract the complete canonical bindings. All times are seconds. -/
structure Event where
  op : Op
  key : Nat
  owner : Nat
  target : Nat
  expected : Nat
  base : Nat
  seq : Nat
  prev : Nat
  token : Nat
  nonce : Nat
  issued : Nat
  now : Nat
  yubikey : Bool
  verified : Bool
  pi : Bool
  merged : Bool
  dacOnly : Bool
  matched : Bool
  strict : Bool   -- pinned registration, independent of the signature method (yubikey)
  deriving DecidableEq, Repr

structure State where
  phase : Phase
  log : List Event
  stamp : Option Event
  deriving DecidableEq, Repr

def initial : State := ⟨.clear, [], none⟩

def prior (xs : List Event) := (xs.head?.map Event.token).getD 0
def inTime (e : Event) : Bool :=
  decide (0 < e.issued ∧ e.issued ≤ e.now ∧ e.now ≤ e.issued + ttl)
def follows (xs : List Event) (e : Event) : Bool :=
  decide (e.seq = xs.length + 1 ∧ e.prev = prior xs)
def sameTip (xs : List Event) (e : Event) : Bool :=
  match xs with
  | [] => false
  | v :: _ => decide (e.target = v.target ∧ e.key = v.key ∧ e.token = v.token ∧ e.seq = v.seq ∧
                       e.base = v.base ∧ e.strict = v.strict)

def facts (s : State) (e : Event) : Fact → Bool
  | .credential => (e.yubikey == e.strict) && e.verified && e.key == e.owner
  | .bound => e.target == e.expected
  | .foreground => e.pi
  | .timely => inTime e
  | .ordered => follows s.log e
  | .unused => !(s.log.map Event.nonce).contains e.nonce
  | .newBase => !(s.log.map Event.base).contains e.base
  | .same => sameTip s.log e
  | .manual => e.merged
  | .scopeOK => e.dacOnly
  | .anchor => e.matched

def permitted (s : State) (e : Event) := allowed s.phase e.op (facts s e)

def writes : Op → Bool
  | .approve | .reject | .revoke => true
  | _ => false

def applyEvent (s : State) (e : Event) (p : Phase) : State :=
  ⟨p, if writes e.op then e :: s.log else s.log,
   match e.op with
   | .freeze => some e
   | .work | .observe => s.stamp
   | _ => none⟩

def step (s : State) (e : Event) : State :=
  if permitted s e then applyEvent s e (nextPhase s.phase e.op) else s

def product (s : State) (e : Event) : State :=
  match lookup s.phase e.op (facts s e) with
  | none => s
  | some p => applyEvent s e p

theorem product_step (s : State) (e : Event) : product s e = step s e := by
  unfold product step permitted
  rw [table_refines]
  by_cases h : allowed s.phase e.op (facts s e) = true <;> simp [h]

theorem product_traces (xs : List Event) (s : State) :
    xs.foldl product s = xs.foldl step s := by
  induction xs generalizing s with
  | nil => rfl
  | cons e tail ih => simp only [List.foldl_cons, product_step, ih]

/-- Independent postcondition on actual rows, with no reference to permission bits. -/
def Approved (xs : List Event) : Prop :=
  ∃ v rest, xs = v :: rest ∧ v.op = .approve ∧ v.yubikey = v.strict ∧ v.verified = true ∧
    v.key = v.owner ∧ v.target = v.expected ∧ v.pi = true ∧
    (0 < v.issued ∧ v.issued ≤ v.now ∧ v.now ≤ v.issued + 86400) ∧
    (v.seq = rest.length + 1 ∧ v.prev = prior rest) ∧
    v.nonce ∉ rest.map Event.nonce ∧ v.base ∉ rest.map Event.base

def Sealed (s : State) : Prop :=
  ∃ m, s.stamp = some m ∧ m.op = .freeze ∧ m.merged = true ∧
    m.dacOnly = true ∧ sameTip s.log m = true

def Safe (s : State) : Prop :=
  ((s.phase = .pending ∨ s.phase = .frozen) → Approved s.log) ∧
  (s.phase = .frozen → Sealed s) ∧ (s.log.map Event.nonce).Nodup

theorem initial_safe : Safe initial := by simp [Safe, initial]

theorem approval_record (s : State) (e : Event) (op : e.op = .approve)
    (ok : permitted s e = true) : s.phase = .clear ∧ Approved (e :: s.log) := by
  simp [permitted, allowed, op, voteChecks, facts, inTime, follows, ttl] at ok
  exact ⟨ok.1, e, s.log, rfl, op, by simpa [and_assoc] using ok.2⟩

theorem append_order (s : State) (e : Event) (ok : permitted s e = true)
    (w : writes e.op = true) :
    e.nonce ∉ s.log.map Event.nonce ∧ e.seq = s.log.length + 1 ∧ e.prev = prior s.log := by
  cases h : e.op <;>
    simp [writes, h, permitted, allowed, voteChecks, revokeChecks, facts, follows] at w ok ⊢ <;>
    (repeat' first | assumption | constructor | (cases ‹_ ∧ _›))

theorem preserve (s : State) (e : Event) (h : Safe s) : Safe (step s e) := by
  unfold step
  split
  next ok =>
    have unique : ((if writes e.op then e :: s.log else s.log).map Event.nonce).Nodup := by
      split
      next w => exact List.nodup_cons.mpr ⟨(append_order s e ok w).1, h.2.2⟩
      next => exact h.2.2
    refine ⟨?_, ?_, unique⟩
    · cases op : e.op <;> simp [applyEvent, op, nextPhase, writes]
      · exact (approval_record s e op ok).2
      · simp [permitted, allowed, op] at ok
        exact h.1 (.inl ok.1)
      · simp [permitted, allowed, op] at ok
        exact h.1 (.inr ok.1)
      · exact h.1
    · cases op : e.op <;> simp [applyEvent, op, nextPhase]
      · simp [permitted, allowed, op, facts] at ok
        exact ⟨e, rfl, op, ok.2.2.2.1, ok.2.2.2.2, ok.2.2.1⟩
      · simp [permitted, allowed, op] at ok
        exact h.2.1 ok.1
      · exact h.2.1
  next => exact h

theorem reachable (xs : List Event) : Safe (xs.foldl product initial) := by
  rw [product_traces]
  have aux (ys : List Event) (s : State) (h : Safe s) : Safe (ys.foldl step s) := by
    induction ys generalizing s with
    | nil => exact h
    | cons e tail ih => exact ih _ (preserve s e h)
  exact aux xs initial initial_safe

theorem work_requires_approval (xs : List Event) (e : Event) (op : e.op = .work)
    (ok : permitted (xs.foldl product initial) e = true) :
    let s := xs.foldl product initial
    Approved s.log ∧ Sealed s ∧ sameTip s.log e = true ∧
      e.matched = true ∧ e.dacOnly = true := by
  have h := reachable xs
  simp [permitted, allowed, op, facts] at ok
  exact ⟨h.1 (.inr ok.1), h.2.1 ok.1, ok.2.2.1, ok.2.2.2.1, ok.2.2.2.2⟩

theorem no_replay (s : State) (e : Event) (used : e.nonce ∈ s.log.map Event.nonce)
    (w : writes e.op = true) : step s e = s := by
  unfold step
  split
  next ok => exact False.elim ((append_order s e ok w).1 used)
  next => rfl

theorem race (s : State) (a b : Event) (ok : permitted s a = true)
    (wa : writes a.op = true) (wb : writes b.op = true) (eq : a.seq = b.seq) :
    step (step s a) b = step s a := by
  have n := (append_order s a ok wa).2.1
  have stop : permitted (step s a) b ≠ true := by
    intro bad
    have m := (append_order _ b bad wb).2.1
    simp [step, ok, applyEvent, wa] at m
    omega
  exact if_neg stop

theorem revoke_clears (s : State) (e : Event) (op : e.op = .revoke)
    (ok : permitted s e = true) :
    (step s e).phase = .clear ∧ (step s e).stamp = none := by
  simp [step, ok, applyEvent, op, nextPhase]

theorem non_authority (s : State) (e : Event) (op : e.op = .observe ∨ e.op = .reset ∨ e.op = .reject) :
    step s e = s ∨ ((step s e).phase = .clear ∧ (step s e).stamp = none) := by
  unfold step
  split
  · rcases op with h | h | h <;> simp [applyEvent, h, nextPhase, writes]
  · exact .inl rfl

theorem freeze_requires_approval (xs : List Event) (e : Event) (op : e.op = .freeze)
    (ok : permitted (xs.foldl product initial) e = true) :
    let s := xs.foldl product initial
    Approved s.log ∧ sameTip s.log e = true ∧ e.merged = true ∧ e.dacOnly = true := by
  simp [permitted, allowed, op, facts] at ok
  exact ⟨(reachable xs).1 (.inl ok.1), ok.2.2.1, ok.2.2.2.1, ok.2.2.2.2⟩

/-- Both directions: a software approval cannot support Strict, nor vice versa. -/
theorem approval_matches_mode (xs : List Event) (e : Event) (op : e.op = .freeze ∨ e.op = .work)
    (ok : permitted (xs.foldl product initial) e = true) :
    ∃ v rest, (xs.foldl product initial).log = v :: rest ∧ v.op = .approve ∧
      v.verified = true ∧ v.strict = e.strict ∧ v.yubikey = e.strict := by
  have h : Approved (xs.foldl product initial).log ∧ sameTip (xs.foldl product initial).log e = true := by
    rcases op with f | w
    · exact ⟨(freeze_requires_approval xs e f ok).1, (freeze_requires_approval xs e f ok).2.1⟩
    · exact ⟨(work_requires_approval xs e w ok).1, (work_requires_approval xs e w ok).2.2.1⟩
  obtain ⟨⟨v, rest, eq, a, method, verified, _⟩, same⟩ := h
  rw [eq] at same
  simp [sameTip] at same
  have mode := same.2.2.2.2.2.symm
  exact ⟨v, rest, eq, a, verified, mode, method.trans mode⟩

theorem wrong_signer_denied (s : State) (e : Event) (op : writes e.op = true)
    (wrong : e.yubikey ≠ e.strict ∨ e.verified = false) : permitted s e = false := by
  have denied : facts s e .credential = false := by
    rcases wrong with h | h <;> simp [facts, h]
  cases h : e.op <;> simp [writes, h] at op <;>
    simp [permitted, allowed, h, voteChecks, revokeChecks, denied]

theorem retained (s : State) (xs : List Event) (e : Event) (used : e ∈ s.log) :
    e ∈ (xs.foldl product s).log := by
  induction xs generalizing s with
  | nil => exact used
  | cons a tail ih =>
    apply ih
    rw [product_step]
    unfold step
    split
    · simp only [applyEvent]
      split
      · exact List.mem_cons_of_mem _ used
      · exact used
    · exact used

theorem nonce_spent (s : State) (a : Event) (xs : List Event) (b : Event)
    (ok : permitted s a = true) (w : writes a.op = true)
    (again : b.nonce = a.nonce) (wb : writes b.op = true) :
    let t := xs.foldl product (product s a)
    permitted t b = false := by
  have ha : a ∈ (product s a).log := by simp [product_step, step, ok, applyEvent, w]
  have hb := retained _ xs _ ha
  simp only
  apply Bool.eq_false_iff.mpr
  intro bad
  exact (append_order _ b bad wb).1 (by rw [again]; exact List.mem_map_of_mem Event.nonce hb)

theorem log_grows (s : State) (xs : List Event) :
    s.log.length ≤ (xs.foldl product s).log.length := by
  induction xs generalizing s with
  | nil => exact Nat.le_refl _
  | cons e tail ih =>
    apply Nat.le_trans _ (ih (product s e))
    rw [product_step]
    unfold step
    split
    · simp only [applyEvent]
      split <;> simp
    · exact Nat.le_refl _

theorem stale_work (xs : List Event) (e : Event) (op : e.op = .work)
    (old : e.seq < (xs.foldl product initial).log.length) :
    permitted (xs.foldl product initial) e = false := by
  apply Bool.eq_false_iff.mpr
  intro ok
  obtain ⟨⟨v, rest, eq, _, _, _, _, _, _, _, order, _⟩, _, same, _⟩ :=
    work_requires_approval xs e op ok
  rw [eq] at same old
  simp [sameTip] at same
  simp only [List.length_cons] at old
  exact (Nat.ne_of_lt old) (same.2.2.2.1.trans order.1)

/-- Any future continuation, including another legitimate approval, rejects the old scope. -/
theorem revoked_never_resumes (xs ys : List Event) (r e : Event)
    (op : r.op = .revoke) (ok : permitted (xs.foldl product initial) r = true)
    (use : e.op = .work) (old : e.seq ≤ (xs.foldl product initial).log.length) :
    permitted ((xs ++ r :: ys).foldl product initial) e = false := by
  apply stale_work _ _ use
  rw [List.foldl_append, List.foldl_cons]
  apply Nat.lt_of_lt_of_le _ (log_grows _ ys)
  rw [product_step, step, if_pos ok]
  simpa [applyEvent, op, writes] using Nat.lt_succ_of_le old

/-- The broker projects any untrusted message (including errors and speculative results)
    to observation, irrespective of fields claimed by the sender. -/
def worker (s : State) (payload : Event) := product s { payload with op := .observe }

theorem worker_inert (s : State) (payload : Event) : worker s payload = s := by
  rw [worker, product_step]
  simp [step, permitted, allowed, applyEvent, writes, nextPhase]

theorem parallel_workers_inert (s : State) (events : List Event) :
    events.foldl worker s = s := by
  induction events with
  | nil => rfl
  | cons e es ih => simpa only [List.foldl_cons, worker_inert] using ih

/-- Even a successful observation cannot publish a job begun before revocation. -/
theorem revoked_job_blocked (xs ys jobs : List Event) (r e : Event)
    (op : r.op = .revoke) (ok : permitted (xs.foldl product initial) r = true)
    (use : e.op = .work) (old : e.seq ≤ (xs.foldl product initial).log.length) :
    permitted (jobs.foldl worker ((xs ++ r :: ys).foldl product initial)) e = false := by
  rw [parallel_workers_inert]
  exact revoked_never_resumes xs ys r e op ok use old

/-- The manual merge marker is separate from the signed ledger. -/
def ledgerPhase : Phase → Phase
  | .frozen => .pending
  | p => p

def rebuild : List Event → State
  | [] => initial
  | e :: rest => product (rebuild rest) e

def Rebuilt (s : State) : Prop :=
  (rebuild s.log).phase = ledgerPhase s.phase ∧ (rebuild s.log).log = s.log

theorem rebuild_step (s : State) (e : Event) (h : Rebuilt s) (supported : e.op ≠ .reset) :
    Rebuilt (step s e) := by
  unfold step
  split
  next ok =>
    obtain ⟨phase, log⟩ := h
    cases op : e.op <;> simp [op] at supported <;>
      simp [Rebuilt, applyEvent, op, writes, nextPhase, rebuild, product_step]
    all_goals simp [permitted, allowed, op, voteChecks, revokeChecks, facts, follows, inTime] at ok
    case freeze => simp [phase, log, ok.1, ledgerPhase]
    case work => simp [phase, log, ok.1, ledgerPhase]
    case observe => simp [phase, log]
    all_goals
      cases at_ : s.phase <;>
        simp_all [step, permitted, allowed, voteChecks, revokeChecks, facts, follows, ledgerPhase, applyEvent,
          writes, nextPhase, inTime, ttl, bne]
  next => exact h

/-- Replaying the ledger yields the live phase, except that a Freeze reads as a pending approval. -/
theorem ledger_rebuilds (xs : List Event) (supported : ∀ e ∈ xs, e.op ≠ .reset) :
    Rebuilt (xs.foldl product initial) := by
  rw [product_traces]
  have aux (ys : List Event) (s : State) (h : Rebuilt s) (ok : ∀ e ∈ ys, e.op ≠ .reset) :
      Rebuilt (ys.foldl step s) := by
    induction ys generalizing s with
    | nil => exact h
    | cons e tail ih =>
      exact ih _ (rebuild_step s e h (ok e (List.mem_cons_self ..))) fun x m => ok x (List.mem_cons_of_mem _ m)
  exact aux xs initial ⟨rfl, rfl⟩ supported

/-- Every new ruling is judged on the replayed ledger exactly as on the live state. -/
theorem ledger_decides (xs : List Event) (supported : ∀ e ∈ xs, e.op ≠ .reset) (e : Event)
    (w : writes e.op = true) :
    let s := xs.foldl product initial
    permitted (rebuild s.log) e = permitted s e := by
  obtain ⟨phase, log⟩ := ledger_rebuilds xs supported
  generalize xs.foldl product initial = s at *
  have ne (p q : Phase) : (p == q) = decide (p = q) := rfl
  cases op : e.op <;> simp [op, writes] at w <;>
    cases at_ : s.phase <;>
      simp_all [permitted, allowed, voteChecks, revokeChecks, facts, follows, ledgerPhase,
        bne]

def exampleVote : Event :=
  ⟨.approve, 7, 7, 23, 23, 3, 1, 0, 42, 1, 1, 86401, true, true, true, false, true, false, true⟩

theorem trustful_path :
    let v := {exampleVote with strict := false, yubikey := false}
    let m := {v with op := .freeze, merged := true}
    let w := {m with op := .work, matched := true}
    permitted ([v, m].foldl product initial) w = true ∧
    permitted ([v, m].foldl product initial) {w with strict := true, yubikey := true} = false := by decide

theorem normal_path :
    let m := {exampleVote with op := .freeze, merged := true}
    let w := {m with op := .work, matched := true}
    permitted (product initial exampleVote) w = false ∧
    lookup ([exampleVote, m].foldl product initial).phase w.op
      (facts ([exampleVote, m].foldl product initial) w) = some .frozen := by decide

/-- `reset` leaves no ledger row, so replay would revive the approval. A future key change must
    start a new ledger or record itself in the old one. -/
theorem unrecorded_reset_revives :
    let s := [exampleVote, {exampleVote with op := .reset}].foldl product initial
    s.phase = .clear ∧ (rebuild s.log).phase = .pending := by decide

end HG1
