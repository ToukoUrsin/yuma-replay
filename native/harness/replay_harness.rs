//! Yuma Debugger native replay harness.
//!
//! Loads one real subnet epoch's recorded raw storage (read from a finney archive node at the block
//! before the epoch) into the pallet's own mock runtime, optionally replaces some storage values
//! (counterfactual overrides), runs subtensor's real `epoch_with_mechanism_budgets` (the call
//! `distribute_emission` makes on chain) and writes the resulting raw storage, per-hotkey payouts and
//! `IncentiveAlphaEmittedToMiners` events. With REPLAY_TRACE set it also captures every log line the
//! epoch emits (`log::trace!` etc.) with its source file and line number.
//!
//! Dropped unchanged into `pallets/subtensor/src/tests/` at any git tag; built with
//! `cargo test -p pallet-subtensor --lib --no-run`. Run the resulting test binary as
//!   REPLAY_INPUT=in.txt REPLAY_OUTPUT=out.txt [REPLAY_OVERRIDES=ov.txt] [REPLAY_TRACE=trace.log] \
//!   ./pallet_subtensor-<hash> tests::replay_harness::replay_harness --exact --test-threads=1
//!
//! Input lines:  netuid N | block E | budgets MINER LOCAL ROOT | kv KEYHEX VALHEX | out NAME KEYHEX |
//!               outp NAME PREFIXHEX (dump every key under a prefix after the epoch)
//! Override lines: kv KEYHEX VALHEX (set) | del KEYHEX (remove) | budgets MINER LOCAL ROOT
#![allow(
    clippy::unwrap_used,
    clippy::indexing_slicing,
    clippy::arithmetic_side_effects,
    clippy::expect_used
)]
use super::mock::*;
use crate::*;
use codec::Encode;
use std::io::{Result as IoResult, Write};
use std::sync::{Arc, Mutex};
use subtensor_runtime_common::{AlphaBalance, NetUid};
use tracing_subscriber::{EnvFilter, layer::SubscriberExt};

fn unhex(s: &str) -> Vec<u8> {
    hex::decode(s.trim_start_matches("0x")).expect("hex")
}

fn capture<R, F: FnOnce() -> R>(f: F) -> (R, String) {
    let _ = tracing_log::LogTracer::init();
    let buf: Arc<Mutex<Vec<u8>>> = Arc::new(Mutex::new(Vec::new()));
    struct Buf(Arc<Mutex<Vec<u8>>>);
    impl Write for Buf {
        fn write(&mut self, b: &[u8]) -> IoResult<usize> {
            self.0.lock().unwrap().extend_from_slice(b);
            Ok(b.len())
        }
        fn flush(&mut self) -> IoResult<()> {
            Ok(())
        }
    }
    let fmt_layer = tracing_subscriber::fmt::layer()
        .with_ansi(false)
        .with_target(false)
        .with_level(false)
        .without_time()
        .with_file(true)
        .with_line_number(true)
        .with_writer({
            let buf = buf.clone();
            move || Buf(buf.clone())
        });
    let sub = tracing_subscriber::registry()
        .with(EnvFilter::new("trace"))
        .with(fmt_layer);
    let r = tracing::subscriber::with_default(sub, f);
    let mut g = buf.lock().unwrap();
    (r, String::from_utf8_lossy(&std::mem::take(&mut *g)).into_owned())
}

fn prefix_dump(prefix: &[u8]) -> Vec<(Vec<u8>, Vec<u8>)> {
    let mut out = Vec::new();
    let mut k = prefix.to_vec();
    while let Some(next) = sp_io::storage::next_key(&k) {
        if !next.starts_with(prefix) {
            break;
        }
        let v = sp_io::storage::get(&next).map(|b| b.to_vec()).unwrap_or_default();
        out.push((next.clone(), v));
        k = next;
    }
    out
}

#[test]
fn replay_harness() {
    let Ok(input) = std::env::var("REPLAY_INPUT") else {
        return;
    };
    let out_path = std::env::var("REPLAY_OUTPUT").unwrap_or_else(|_| "replay_out.txt".into());
    let trace_path = std::env::var("REPLAY_TRACE").ok().filter(|s| !s.is_empty());
    let mut netuid = 0u16;
    let mut block = 0u64;
    let mut budgets = (0u64, 0u64, 0u64);
    let mut kvs: Vec<(Vec<u8>, Vec<u8>)> = Vec::new();
    let mut outs: Vec<(String, Vec<u8>)> = Vec::new();
    let mut outps: Vec<(String, Vec<u8>)> = Vec::new();
    for line in std::fs::read_to_string(&input).unwrap().lines() {
        let p: Vec<&str> = line.split_whitespace().collect();
        match p.first().copied() {
            Some("netuid") => netuid = p[1].parse().unwrap(),
            Some("block") => block = p[1].parse().unwrap(),
            Some("budgets") => {
                budgets = (p[1].parse().unwrap(), p[2].parse().unwrap(), p[3].parse().unwrap())
            }
            Some("kv") => kvs.push((unhex(p[1]), unhex(p.get(2).copied().unwrap_or("")))),
            Some("out") => outs.push((p[1].to_string(), unhex(p[2]))),
            Some("outp") => outps.push((p[1].to_string(), unhex(p[2]))),
            _ => {}
        }
    }
    // overrides: applied after the recorded state, before the epoch
    let mut sets: Vec<(Vec<u8>, Vec<u8>)> = Vec::new();
    let mut dels: Vec<Vec<u8>> = Vec::new();
    let mut n_overrides = 0usize;
    if let Ok(ov) = std::env::var("REPLAY_OVERRIDES") {
        if !ov.is_empty() {
            for line in std::fs::read_to_string(&ov).unwrap().lines() {
                let p: Vec<&str> = line.split_whitespace().collect();
                match p.first().copied() {
                    Some("kv") => {
                        sets.push((unhex(p[1]), unhex(p.get(2).copied().unwrap_or(""))));
                        n_overrides += 1
                    }
                    Some("del") => {
                        dels.push(unhex(p[1]));
                        n_overrides += 1
                    }
                    Some("budgets") => {
                        budgets =
                            (p[1].parse().unwrap(), p[2].parse().unwrap(), p[3].parse().unwrap());
                        n_overrides += 1
                    }
                    _ => {}
                }
            }
        }
    }
    new_test_ext(block).execute_with(|| {
        for (k, v) in &kvs {
            sp_io::storage::set(k, v);
        }
        for (k, v) in &sets {
            sp_io::storage::set(k, v);
        }
        for k in &dels {
            sp_io::storage::clear(k);
        }
        System::set_block_number(block);
        System::reset_events();
        let net = NetUid::from(netuid);
        let run = || {
            let t0 = std::time::Instant::now();
            let e = SubtensorModule::epoch_with_mechanism_budgets(
                net,
                AlphaBalance::from(budgets.0),
                AlphaBalance::from(budgets.1),
                AlphaBalance::from(budgets.2),
            );
            (e, t0.elapsed().as_micros())
        };
        let (emitted, epoch_us) = if let Some(tp) = &trace_path {
            let (r, logs) = capture(run);
            std::fs::write(tp, logs).unwrap();
            r
        } else {
            run()
        };
        let mut f = std::io::BufWriter::new(std::fs::File::create(&out_path).unwrap());
        writeln!(f, "epoch_us {epoch_us}").unwrap();
        writeln!(f, "kv_loaded {}", kvs.len()).unwrap();
        writeln!(f, "overrides {n_overrides}").unwrap();
        writeln!(f, "budgets {} {} {}", budgets.0, budgets.1, budgets.2).unwrap();
        for (name, key) in &outs {
            let v = sp_io::storage::get(key)
                .map(|b| hex::encode(&b[..]))
                .unwrap_or_default();
            writeln!(f, "OUT {name} {v}").unwrap();
        }
        for (name, prefix) in &outps {
            for (k, v) in prefix_dump(prefix) {
                writeln!(f, "OUTP {name} {} {}", hex::encode(k), hex::encode(v)).unwrap();
            }
        }
        for (hk, server, validator) in emitted {
            writeln!(
                f,
                "EMIT {} {} {}",
                hex::encode(hk.encode()),
                u64::from(server),
                u64::from(validator)
            )
            .unwrap();
        }
        for rec in System::events() {
            if let RuntimeEvent::SubtensorModule(Event::IncentiveAlphaEmittedToMiners {
                netuid,
                emissions,
            }) = &rec.event
            {
                let v: Vec<String> = emissions.iter().map(|a| u64::from(*a).to_string()).collect();
                writeln!(f, "EVENT IncentiveAlphaEmittedToMiners {:?} {}", netuid, v.join(",")).unwrap();
            }
        }
    });
    println!("replay_harness wrote {out_path}");
}
