import Dag
open Dag

/-- Read natural numbers from one line. Lists are preceded by their length. -/
abbrev Reader := StateT (List Nat) (Except String)

def next : Reader Nat := do
  match ← get with
  | [] => throw "short request"
  | x :: rest => set rest; return x

def flag : Reader Bool := return (← next) == 1

def many (item : Reader α) : Reader (List α) := do
  let count ← next
  (List.range count).mapM fun _ => item

def node : Reader Node := do
  return ⟨← next, ← flag, ← many (return (← next, ← next)),
    ← many (return (← next, if ← flag then .frozen else .pass))⟩

def input : Reader ((Nat × Nat) × Nat) := return ((← next, ← next), ← next)

def receipt : Reader Receipt := return ⟨← next, ← next, ← many input, ← flag⟩

def find [BEq α] (xs : List (α × β)) (key : α) : Option β := (xs.find? (·.1 == key)).map Prod.snd

def world : Reader World := do
  let env ← next
  let subjects ← many (return (← next, ← next))
  let ports ← many input
  let receipts ← many (return (← next, ← receipt))
  return ⟨env, fun i => (find subjects i).getD 0, fun p => (find ports p).getD 0, find receipts⟩

def bit (b : Bool) : String := if b then "1" else "0"

def answer : Reader String := do
  let gate ← next
  match compile gate (← many node) with
  | .error e => return ((reprStr e).splitOn ".").getLast!
  | .ok order =>
    let ids := " ".intercalate (order.map fun n => toString n.id)
    if (← get).isEmpty then return ids
    let w ← world
    let known := final w order
    return ids ++ " | " ++ " ".intercalate (order.map fun n =>
      let r := known n.id
      bit r.valid ++ bit r.unlocked ++ bit r.frozen ++ bit (starts n known))

partial def main : IO Unit := do
  let stdin ← IO.getStdin
  let rec loop : IO Unit := do
    let line ← stdin.getLine
    if line.isEmpty then return
    match (answer.run ((line.trim.splitOn " ").map String.toNat!)) with
    | .ok (text, _) => IO.println text
    | .error text => throw (IO.userError text)
    loop
  loop
