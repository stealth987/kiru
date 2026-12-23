//! MCP over stdio, written by hand: one JSON-RPC message per line, nothing but protocol on stdout.
use crate::{config::Config, tools};
use serde_json::{json, Value};
use std::io::{BufRead, Write};

pub fn serve(cfg: &Config) {
    let stdout = std::io::stdout();
    // bytes, not lines(): one line that isn't UTF-8 would end lines() and with it the server
    for line in std::io::stdin().lock().split(b'\n').map_while(Result::ok) {
        let line = String::from_utf8_lossy(&line);
        if line.trim().is_empty() {
            continue;
        }
        let reply = match serde_json::from_str::<Value>(&line) {
            Ok(m) => handle(cfg, &m),
            Err(_) => Some(json!({ "jsonrpc": "2.0", "id": null, "error": { "code": -32700, "message": "parse error" } })),
        };
        if let Some(r) = reply {
            let mut out = stdout.lock();
            let _ = writeln!(out, "{r}");
            let _ = out.flush();
        }
    }
}

const VERSIONS: [&str; 4] = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"];

/// The frames themselves, so a model that can see gets pictures and not just file names. A dozen at most:
/// each costs the model about a thousand tokens of context.
fn pictures(v: &Value) -> Vec<Value> {
    let files: Vec<&str> = v["frames"].as_array().into_iter().flatten().filter_map(Value::as_str).collect();
    if files.len() > 12 {
        return vec![json!({ "type": "text", "text": format!("{} frames is too many to show; ask for 12 or fewer (a larger `every`, or `at`) to see them", files.len()) })];
    }
    files
        .iter()
        .filter_map(|f| std::fs::read(f).ok())
        .map(|b| json!({ "type": "image", "mimeType": "image/jpeg", "data": base64(&b) }))
        .collect()
}

fn base64(b: &[u8]) -> String {
    const T: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut s = String::with_capacity(b.len().div_ceil(3) * 4);
    for c in b.chunks(3) {
        let n = (c[0] as u32) << 16 | (*c.get(1).unwrap_or(&0) as u32) << 8 | *c.get(2).unwrap_or(&0) as u32;
        for i in 0..4 {
            s.push(if i <= c.len() { T[(n >> (18 - 6 * i)) as usize & 63] as char } else { '=' });
        }
    }
    s
}

pub fn handle(cfg: &Config, m: &Value) -> Option<Value> {
    let id = m.get("id")?.clone(); // no id = notification (e.g. notifications/initialized): no reply
    let result: Result<Value, Value> = match m["method"].as_str().unwrap_or("") {
        "initialize" => Ok(json!({
            // the client's version if this server speaks it, else the newest one it does
            "protocolVersion": m["params"]["protocolVersion"].as_str().filter(|v| VERSIONS.contains(v)).unwrap_or(VERSIONS[0]),
            "capabilities": { "tools": {} },
            "serverInfo": { "name": "kiru", "version": env!("CARGO_PKG_VERSION") },
        })),
        "ping" => Ok(json!({})),
        "tools/list" => Ok(json!({ "tools": tools::list() })),
        "tools/call" => {
            let name = m["params"]["name"].as_str().unwrap_or("");
            if !tools::TOOLS.iter().any(|t| t.0 == name) {
                Err(json!({ "code": -32602, "message": format!("unknown tool '{name}'") }))
            } else {
                let args = m["params"].get("arguments").cloned().unwrap_or(json!({}));
                let r = tools::dispatch(cfg, name, &args);
                let text = match &r {
                    Ok(v) => serde_json::to_string_pretty(v).unwrap_or_default(),
                    Err(e) => e.clone(),
                };
                let mut content = vec![json!({ "type": "text", "text": text })];
                if let (Ok(v), "extract_frames") = (&r, name) {
                    content.extend(pictures(v));
                }
                Ok(json!({ "content": content, "isError": r.is_err() }))
            }
        }
        other => Err(json!({ "code": -32601, "message": format!("method not found: {other}") })),
    };
    Some(match result {
        Ok(r) => json!({ "jsonrpc": "2.0", "id": id, "result": r }),
        Err(e) => json!({ "jsonrpc": "2.0", "id": id, "error": e }),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cfg() -> Config {
        Config::load().unwrap()
    }

    #[test]
    fn base64_matches_the_standard() {
        assert_eq!([base64(b"Man"), base64(b"Ma"), base64(b"M"), base64(b"")], ["TWFu", "TWE=", "TQ==", ""]);
        assert_eq!(base64(&[0xff, 0xfe, 0xfd, 0x00]), "//79AA==");
    }

    #[test]
    fn handshake_list_and_errors() {
        let c = cfg();
        let r = handle(&c, &json!({"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}})).unwrap();
        assert_eq!(r["result"]["serverInfo"]["name"], "kiru");
        assert_eq!(r["result"]["protocolVersion"], "2025-11-25");
        let old = handle(&c, &json!({"jsonrpc":"2.0","id":9,"method":"initialize","params":{"protocolVersion":"1999-01-01"}})).unwrap();
        assert_eq!(old["result"]["protocolVersion"], "2025-11-25");
        assert!(handle(&c, &json!({"jsonrpc":"2.0","method":"notifications/initialized"})).is_none());
        let l = handle(&c, &json!({"jsonrpc":"2.0","id":2,"method":"tools/list"})).unwrap();
        assert!(l["result"]["tools"].as_array().unwrap().iter().any(|t| t["name"] == "save_clip"));
        let bad = handle(&c, &json!({"jsonrpc":"2.0","id":3,"method":"nope"})).unwrap();
        assert_eq!(bad["error"]["code"], -32601);
        let unk = handle(&c, &json!({"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"rm_rf"}})).unwrap();
        assert_eq!(unk["error"]["code"], -32602);
        // a tool error is a result with isError, not a protocol error
        let e = handle(&c, &json!({"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"trim_clip","arguments":{"id":"../x","start":0,"end":1}}})).unwrap();
        assert_eq!(e["result"]["isError"], true);
    }
}
