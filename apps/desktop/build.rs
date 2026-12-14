fn main() {
    // generate_context! embeds the frontend. Rebuild after JS/HTML-only edits too.
    println!("cargo:rerun-if-changed=ui");
    tauri_build::build();
}
