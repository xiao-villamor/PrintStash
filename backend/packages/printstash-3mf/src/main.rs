//! `printstash-3mf measure <path> [--max-faces N] [--max-xml-bytes N]
//!     [--topology-max-faces N] [--max-memory-bytes N] [--timeout-ms N]`
//! `printstash-3mf contract`
//! `printstash-3mf stl-to-3mf <path>` and `normalize-3mf <path>` write the
//! canonical package to stdout.
//! `printstash-3mf orca-to-bambu <path>` and `bambu-to-orca <path>` convert projects.
//!
//! A refusal is a valid answer and exits 0; only misuse exits non-zero.

use std::fs::File;
use std::io::{self, Read, StdoutLock};
use std::path::PathBuf;
use std::process::ExitCode;
use std::str::FromStr;
use std::time::Duration;

use printstash_3mf::{
    Budget, Control, Limits, Memory, Outcome, ProjectConversion, Topology, TopologyBudget,
    contract, convert_project, export_stl, measure_path, normalize_3mf, outcome_json, status_bytes,
};

const USAGE: &str = "usage: printstash-3mf measure <path> [--max-faces N] [--max-xml-bytes N] \
[--topology-max-faces N] [--max-memory-bytes N] [--timeout-ms N] | printstash-3mf contract | printstash-3mf (stl-to-3mf | normalize-3mf | orca-to-bambu | bambu-to-orca) <path>";

fn usage(message: &str) -> ExitCode {
    eprintln!("{message}\n{USAGE}");
    ExitCode::from(2)
}

fn value<T: FromStr>(flag: &str, raw: Option<String>) -> Result<T, String> {
    raw.and_then(|raw| raw.parse().ok())
        .ok_or_else(|| format!("{flag} needs a non-negative integer"))
}

#[derive(Default)]
struct Request {
    path: Option<PathBuf>,
    max_faces: Option<usize>,
    max_xml_bytes: Option<u64>,
    topology_max_faces: Option<usize>,
    max_memory_bytes: Option<usize>,
    timeout_ms: Option<u64>,
}

fn parse(mut args: impl Iterator<Item = String>) -> Result<Request, String> {
    let mut request = Request::default();
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--max-faces" => request.max_faces = Some(value(&arg, args.next())?),
            "--max-xml-bytes" => request.max_xml_bytes = Some(value(&arg, args.next())?),
            "--topology-max-faces" => {
                request.topology_max_faces = Some(value(&arg, args.next())?);
            }
            "--max-memory-bytes" => request.max_memory_bytes = Some(value(&arg, args.next())?),
            "--timeout-ms" => request.timeout_ms = Some(value(&arg, args.next())?),
            _ if request.path.is_none() && !arg.starts_with("--") => {
                request.path = Some(arg.into());
            }
            _ => return Err(format!("unexpected argument {arg}")),
        }
    }
    Ok(request)
}

fn run(request: Request) -> Outcome {
    let budget = Budget::new(
        request.max_faces.unwrap_or(contract::MAX_ANALYSIS_FACES),
        request
            .max_xml_bytes
            .unwrap_or(contract::DEFAULT_MAX_XML_BYTES),
    );
    let topology = request
        .topology_max_faces
        .map(TopologyBudget::new)
        .transpose()
        .map(|budget| budget.map_or(Topology::PerResource, Topology::Global));
    let mut limits = Limits::default();
    if let Some(bytes) = request.max_memory_bytes {
        limits = limits.with_max_memory(bytes);
    }
    if let Some(ms) = request.timeout_ms {
        limits = limits.with_timeout(Duration::from_millis(ms));
    }
    let path = request.path.expect("checked by the caller");
    match budget.and_then(|budget| topology.map(|topology| (budget, topology))) {
        Ok((budget, topology)) => measure_path(&path, budget, topology, limits),
        Err(error) => Outcome {
            result: Err(error),
            telemetry: Default::default(),
        },
    }
}

fn file_command(
    mut args: impl Iterator<Item = String>,
    convert: impl FnOnce(&[u8], StdoutLock<'_>) -> Result<(), Box<dyn std::error::Error>>,
) -> ExitCode {
    let Some(path) = args.next().filter(|_| args.next().is_none()) else {
        return usage("conversion needs one input path");
    };
    let result = (|| {
        let mut source = Vec::new();
        File::open(path)?
            .take(contract::MAX_ARCHIVE_BYTES + 1)
            .read_to_end(&mut source)?;
        convert(&source, io::stdout().lock())
    })();
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("{error}");
            ExitCode::FAILURE
        }
    }
}

fn main() -> ExitCode {
    let baseline_rss_bytes = status_bytes("VmRSS:");
    let mut args = std::env::args().skip(1);
    match args.next().as_deref() {
        Some("contract") if args.next().is_none() => {
            println!("{}", contract::describe());
            ExitCode::SUCCESS
        }
        Some("stl-to-3mf") => file_command(args, |input, output| {
            export_stl(input, output, Budget::default(), &Control::unlimited())?;
            Ok(())
        }),
        Some("normalize-3mf") => file_command(args, |input, output| {
            normalize_3mf(
                std::io::Cursor::new(input),
                output,
                Budget::default(),
                &Control::unlimited(),
            )?;
            Ok(())
        }),
        Some("orca-to-bambu") => file_command(args, |input, output| {
            convert_project(
                input,
                output,
                ProjectConversion::OrcaToBambu,
                &Control::unlimited(),
            )?;
            Ok(())
        }),
        Some("bambu-to-orca") => file_command(args, |input, output| {
            convert_project(
                input,
                output,
                ProjectConversion::BambuToOrca,
                &Control::unlimited(),
            )?;
            Ok(())
        }),
        Some("measure") => {
            let request = match parse(args) {
                Ok(request) if request.path.is_some() => request,
                Ok(_) => return usage("missing path"),
                Err(message) => return usage(&message),
            };
            let outcome = run(request);
            let memory = Memory {
                baseline_rss_bytes,
                peak_rss_bytes: status_bytes("VmHWM:"),
            };
            println!("{}", outcome_json(&outcome, memory));
            ExitCode::SUCCESS
        }
        _ => usage("unknown command"),
    }
}
