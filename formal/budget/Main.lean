import Budget
open Budget

def vector (xs : Array Nat) (start : Nat) : Vector4
  | .area => xs[start]!
  | .current => xs[start + 1]!
  | .power => xs[start + 2]!
  | .noise => xs[start + 3]!

/-- One request per line. The first word selects the function under test. -/
def answer (line : String) : Except String String := do
  let words := line.splitOn " "
  let some ints := words.tail!.mapM String.toInt? | throw "bad number"
  let xs := (ints.map Int.toNat).toArray
  match words.head! with
  | "sum" | "rss" =>
    let r := if words.head! == "sum" then Rule.sum else .rss
    let vs := xs.toList.tail!
    return s!"{used r vs} {decide (Fits r xs[0]! vs)} {total r vs}"
  | "ceil" => return toString ((xs[0]! + xs[1]! - 1) / xs[1]!)
  | "ppm" => return toString (ints[0]! * 1000000 / ints[1]!)
  | "apply" =>
    let flag := fun (i : Nat) => xs[i]! == 1
    return toString (applicable (flag 0) (flag 1) (flag 2) (flag 3) (flag 4) (flag 5))
  | "transfer" =>
    let blocks := xs[0]!
    let rows := 3 + 4 * 3
    let history := rows + 4 * blocks
    let p : Plan := ⟨fun k => vector xs (rows + 4 * k),
      (List.range ((xs.size - history) / 2)).map fun i => (xs[history + 2 * i]!, xs[history + 2 * i + 1]!)⟩
    match transfer blocks (vector xs 3) p ⟨xs[1]!, xs[2]!, vector xs 7, vector xs 11⟩ with
    | none => return "none"
    | some q => return " ".intercalate ((List.range blocks).flatMap fun k => axes.map fun a => toString (q.alloc k a))
  | other => throw s!"unknown request {other}"

partial def main : IO Unit := do
  let stdin ← IO.getStdin
  let rec loop : IO Unit := do
    let line ← stdin.getLine
    if line.isEmpty then return
    match answer line.trim with
    | .ok text => IO.println text
    | .error text => throw (IO.userError text)
    loop
  loop
