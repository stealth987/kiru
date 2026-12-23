fn main() {
    println!("cargo:rerun-if-changed=assets/kiru.rc");
    println!("cargo:rerun-if-changed=assets/kiru.ico");
    println!("cargo:rerun-if-changed=assets/kiru.manifest");
    embed_resource::compile("assets/kiru.rc", embed_resource::NONE).manifest_optional().unwrap();
}
