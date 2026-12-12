//! Own-process Windows service. SCM supplies control events on its own
//! thread. Paths come only from the administrator's registered command line.
use std::{ffi::OsString, path::PathBuf, sync::OnceLock, time::Duration};

use anyhow::{Context, Result, ensure};
use tokio::{runtime::Builder, sync::oneshot};
use windows_service::{
    define_windows_service,
    service::{
        ServiceControl, ServiceControlAccept, ServiceExitCode, ServiceState, ServiceStatus,
        ServiceType,
    },
    service_control_handler::{self, ServiceControlHandlerResult, ServiceStatusHandle},
    service_dispatcher,
};

const NAME: &str = "PrintStashConnect";
static PATHS: OnceLock<(PathBuf, PathBuf)> = OnceLock::new();

pub fn serve(directory: PathBuf, config: PathBuf) -> Result<()> {
    ensure!(
        directory.is_absolute() && config.is_absolute(),
        "service paths must be absolute"
    );
    ensure!(PATHS.set((directory, config)).is_ok(), "already registered");
    service_dispatcher::start(NAME, ffi_main)?;
    Ok(())
}

define_windows_service!(ffi_main, service_main);

fn service_main(_: Vec<OsString>) {
    let (stop, shutdown) = oneshot::channel();
    let mut stop = Some(stop);
    let Ok(handle) = service_control_handler::register(NAME, move |event| match event {
        ServiceControl::Stop | ServiceControl::Shutdown => {
            if let Some(sender) = stop.take() {
                let _ = sender.send(());
            }
            ServiceControlHandlerResult::NoError
        }
        ServiceControl::Interrogate => ServiceControlHandlerResult::NoError,
        _ => ServiceControlHandlerResult::NotImplemented,
    }) else {
        return;
    };
    let result = run(handle, shutdown);
    let mut stopped = status(ServiceState::Stopped);
    if result.is_err() {
        // Report failure to SCM for recovery, without disclosing printer
        // details or credentials in the event log.
        stopped.exit_code = ServiceExitCode::ServiceSpecific(1);
    }
    let _ = handle.set_service_status(stopped);
}

fn status(state: ServiceState) -> ServiceStatus {
    let pending = matches!(
        state,
        ServiceState::StartPending | ServiceState::StopPending
    );
    ServiceStatus {
        service_type: ServiceType::OWN_PROCESS,
        current_state: state,
        controls_accepted: if state == ServiceState::Running {
            ServiceControlAccept::STOP | ServiceControlAccept::SHUTDOWN
        } else {
            ServiceControlAccept::empty()
        },
        exit_code: ServiceExitCode::Win32(0),
        checkpoint: u32::from(pending),
        wait_hint: if pending {
            Duration::from_secs(15)
        } else {
            Duration::ZERO
        },
        process_id: None,
    }
}

fn run(handle: ServiceStatusHandle, shutdown: oneshot::Receiver<()>) -> Result<()> {
    handle.set_service_status(status(ServiceState::StartPending))?;
    let (directory, config) = PATHS.get().context("missing service paths")?;
    let runtime = Builder::new_current_thread().enable_all().build()?;
    runtime.block_on(async {
        let agent = crate::lab::run(directory, config);
        tokio::pin!(agent);
        // Poll once before advertising Running. Local startup failures
        // (credentials, journal, configuration) must fail Start-Service,
        // but an unreachable gateway is a normal reconnecting state.
        tokio::select! {
            biased;
            result=&mut agent => return result,
            ()=std::future::ready(()) => {}
        }
        handle.set_service_status(status(ServiceState::Running))?;
        tokio::select! {
            result=agent => result,
            _=shutdown => {
                handle.set_service_status(status(ServiceState::StopPending))?;
                Ok(())
            }
        }
    })
}
