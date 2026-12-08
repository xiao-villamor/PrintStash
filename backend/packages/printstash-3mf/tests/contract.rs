//! The reader's constants are the frozen reference contract, not a copy of it.

use std::path::Path;

#[test]
fn constants_match_the_committed_reference_contract() {
    let path =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("../../benchmarks/mesh/rust-3mf-contract.json");
    let committed: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(path).expect("contract file")).expect("json");
    let described = printstash_3mf::contract::describe();
    for (key, value) in described.as_object().expect("object") {
        assert_eq!(&committed[key], value, "contract field {key}");
    }
}
