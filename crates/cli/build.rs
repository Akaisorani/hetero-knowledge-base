fn main() {
    println!("cargo:rerun-if-changed=../../resources/windows.manifest");
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows")
        && std::env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("msvc")
    {
        let manifest = std::path::Path::new(&std::env::var("CARGO_MANIFEST_DIR").unwrap())
            .join("../../resources/windows.manifest");
        println!("cargo:rustc-link-arg-bin=kb=/MANIFEST:EMBED");
        // Reserve room for DataFusion's recursive planning of correlated joins.
        println!("cargo:rustc-link-arg-bin=kb=/STACK:8388608");
        println!(
            "cargo:rustc-link-arg-bin=kb=/MANIFESTINPUT:{}",
            manifest.display()
        );
    }
}
