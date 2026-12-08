use std::process::Command;

#[test]
fn persists_across_independent_processes() {
    let directory = tempfile::tempdir().unwrap();
    let output = Command::new(env!("CARGO_BIN_EXE_kb"))
        .args(["smoke", "--data-dir"])
        .arg(directory.path().join("知识库 smoke data"))
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "stdout: {}\nstderr: {}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
    assert!(String::from_utf8_lossy(&output.stdout).contains("PASS:"));
}

#[test]
fn missing_database_fails_without_creating_a_catalog() {
    let directory = tempfile::tempdir().unwrap();
    let output = Command::new(env!("CARGO_BIN_EXE_kb"))
        .arg("__smoke-verify")
        .arg(directory.path())
        .output()
        .unwrap();
    assert!(!output.status.success());
    assert!(!directory.path().join("catalog.db").exists());
    assert!(!String::from_utf8_lossy(&output.stdout).contains("PASS:"));
}

#[test]
fn existing_directory_is_never_overwritten() {
    let directory = tempfile::tempdir().unwrap();
    let sentinel = directory.path().join("sentinel.txt");
    std::fs::write(&sentinel, "keep").unwrap();
    let output = Command::new(env!("CARGO_BIN_EXE_kb"))
        .arg("__smoke-write")
        .arg(directory.path())
        .output()
        .unwrap();
    assert!(!output.status.success());
    assert_eq!(std::fs::read_to_string(sentinel).unwrap(), "keep");
    assert!(!directory.path().join("catalog.db").exists());
}
