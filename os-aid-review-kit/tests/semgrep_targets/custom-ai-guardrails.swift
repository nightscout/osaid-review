func load() {
    // ruleid: empty-catch-braces
    do { try risky() } catch {}
    // ok: empty-catch-braces
    do { try risky() } catch { print(error) }
}

func dose() -> Double {
    // ruleid: unfinished-stub
    fatalError("Not implemented")
}

func risky() throws {}

// ruleid: hardcoded-ip-address
let host = "35.212.238.205"
// ok: hardcoded-ip-address
/// development versions increment with a fourth component (e.g., `0.5.0.1`, `0.5.0.2`)
let n = 2
    // ruleid: hardcoded-ip-address
    * ("10.0.0.1".count)
