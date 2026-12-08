//! Per-operation resources: a ceiling on tracked memory, a deadline and a
//! cooperative cancellation flag.
//!
//! A [`Control`] belongs to exactly one operation on one thread. Nothing here
//! is global or shared except a [`CancelToken`], which another thread may set.
//! Work polls the control at bounded intervals, so an interruption is noticed
//! within a small, fixed amount of work and unwinds through ordinary errors:
//! every tracked buffer is released by its [`Charge`] guard on the way out.

use std::cell::Cell;
use std::mem::size_of;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use crate::error::{ReadError, Result};

/// A flag another thread sets to stop an operation at its next poll.
#[derive(Debug, Clone, Default)]
pub struct CancelToken(Arc<AtomicBool>);

impl CancelToken {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn cancel(&self) {
        self.0.store(true, Ordering::Release);
    }

    pub fn is_cancelled(&self) -> bool {
        self.0.load(Ordering::Acquire)
    }
}

/// Why an operation stopped before finishing, independent of its input.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Interruption {
    /// The caller cancelled it.
    Cancelled,
    /// It ran past the caller's deadline.
    DeadlineExceeded,
    /// A tracked allocation would have passed the memory ceiling.
    MemoryLimit,
}

impl Interruption {
    pub const ALL: &[Interruption] = &[
        Interruption::Cancelled,
        Interruption::DeadlineExceeded,
        Interruption::MemoryLimit,
    ];

    pub fn code(self) -> &'static str {
        match self {
            Self::Cancelled => "cancelled",
            Self::DeadlineExceeded => "deadline_exceeded",
            Self::MemoryLimit => "memory_limit",
        }
    }
}

/// What one operation may spend. Every field is optional; [`Limits::default`]
/// spends without bound, as the reference contract alone would.
#[derive(Debug, Clone, Default)]
pub struct Limits {
    max_memory_bytes: Option<usize>,
    deadline: Option<Instant>,
    cancel: Option<CancelToken>,
}

impl Limits {
    pub fn with_max_memory(mut self, bytes: usize) -> Self {
        self.max_memory_bytes = Some(bytes);
        self
    }

    /// A deadline `timeout` from now. A timeout too large to represent is
    /// the same as none.
    pub fn with_timeout(mut self, timeout: Duration) -> Self {
        self.deadline = Instant::now().checked_add(timeout);
        self
    }

    pub fn with_deadline(mut self, deadline: Instant) -> Self {
        self.deadline = Some(deadline);
        self
    }

    pub fn with_cancel(mut self, token: CancelToken) -> Self {
        self.cancel = Some(token);
        self
    }
}

/// Polls between real checks: cheap enough per XML event or triangle, and
/// still well under a millisecond of work between them.
const POLL_INTERVAL: u32 = 1024;

/// The resources of one operation. Not `Sync`: create one per operation.
#[derive(Debug)]
pub struct Control {
    limits: Limits,
    used: Cell<usize>,
    peak: Cell<usize>,
    countdown: Cell<u32>,
}

impl Control {
    pub fn new(limits: Limits) -> Self {
        Self {
            limits,
            used: Cell::new(0),
            peak: Cell::new(0),
            countdown: Cell::new(POLL_INTERVAL),
        }
    }

    pub fn unlimited() -> Self {
        Self::new(Limits::default())
    }

    /// Stop now if cancelled or past the deadline.
    pub fn check(&self) -> Result<()> {
        if self
            .limits
            .cancel
            .as_ref()
            .is_some_and(CancelToken::is_cancelled)
        {
            return Err(Interruption::Cancelled.into());
        }
        if self
            .limits
            .deadline
            .is_some_and(|deadline| Instant::now() >= deadline)
        {
            return Err(Interruption::DeadlineExceeded.into());
        }
        Ok(())
    }

    /// [`Control::check`], at most once every [`POLL_INTERVAL`] calls.
    #[inline]
    pub fn tick(&self) -> Result<()> {
        let left = self.countdown.get() - 1;
        if left == 0 {
            self.countdown.set(POLL_INTERVAL);
            return self.check();
        }
        self.countdown.set(left);
        Ok(())
    }

    /// Reserve `bytes` of tracked memory before allocating them.
    pub fn charge(&self, bytes: usize) -> Result<Charge<'_>> {
        self.reserve(bytes)?;
        Ok(Charge {
            control: self,
            bytes,
        })
    }

    /// Reserve room for `count` values of `T`.
    pub fn charge_for<T>(&self, count: usize) -> Result<Charge<'_>> {
        self.charge(bytes_for::<T>(count)?)
    }

    fn reserve(&self, bytes: usize) -> Result<()> {
        let used = self
            .used
            .get()
            .checked_add(bytes)
            .ok_or(Interruption::MemoryLimit)?;
        if self
            .limits
            .max_memory_bytes
            .is_some_and(|limit| used > limit)
        {
            return Err(Interruption::MemoryLimit.into());
        }
        self.used.set(used);
        self.peak.set(self.peak.get().max(used));
        Ok(())
    }

    /// Tracked bytes currently reserved.
    pub fn used_bytes(&self) -> usize {
        self.used.get()
    }

    /// The most tracked bytes reserved at once during this operation.
    pub fn peak_bytes(&self) -> usize {
        self.peak.get()
    }
}

/// `count * size_of::<T>()`, refused as over budget when it overflows.
pub fn bytes_for<T>(count: usize) -> Result<usize> {
    count
        .checked_mul(size_of::<T>())
        .ok_or(ReadError::Interrupted(Interruption::MemoryLimit))
}

/// Tracked memory, released when the guard drops.
#[derive(Debug)]
#[must_use = "a charge is released as soon as it is dropped"]
pub struct Charge<'c> {
    control: &'c Control,
    bytes: usize,
}

impl Charge<'_> {
    /// Grow this reservation to at least `bytes`, never shrinking it.
    pub fn grow_to(&mut self, bytes: usize) -> Result<()> {
        if bytes > self.bytes {
            self.control.reserve(bytes - self.bytes)?;
            self.bytes = bytes;
        }
        Ok(())
    }
}

impl Drop for Charge<'_> {
    fn drop(&mut self) {
        self.control.used.set(self.control.used.get() - self.bytes);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn charges_are_released_and_the_peak_is_kept() {
        let control = Control::new(Limits::default().with_max_memory(100));
        {
            let _a = control.charge(60).unwrap();
            let mut b = control.charge(30).unwrap();
            assert_eq!(control.used_bytes(), 90);
            assert_eq!(b.grow_to(41).unwrap_err(), Interruption::MemoryLimit.into());
            b.grow_to(40).unwrap();
        }
        assert_eq!((control.used_bytes(), control.peak_bytes()), (0, 100));
    }

    #[test]
    fn a_charge_at_exactly_the_ceiling_is_admitted() {
        let control = Control::new(Limits::default().with_max_memory(8));
        assert!(control.charge_for::<u64>(1).is_ok());
        assert!(control.charge(9).is_err());
    }

    #[test]
    fn an_overflowing_size_is_a_memory_refusal() {
        assert_eq!(
            bytes_for::<[f64; 3]>(usize::MAX).unwrap_err(),
            Interruption::MemoryLimit.into()
        );
        let control = Control::unlimited();
        let _held = control.charge(usize::MAX).unwrap();
        assert!(control.charge(1).is_err());
    }

    #[test]
    fn cancellation_is_seen_by_the_next_check() {
        let token = CancelToken::new();
        let control = Control::new(Limits::default().with_cancel(token.clone()));
        assert!(control.check().is_ok());
        token.cancel();
        assert_eq!(control.check(), Err(Interruption::Cancelled.into()));
    }

    #[test]
    fn tick_checks_within_one_poll_interval() {
        let token = CancelToken::new();
        let control = Control::new(Limits::default().with_cancel(token.clone()));
        token.cancel();
        let polls = (0..POLL_INTERVAL).take_while(|_| control.tick().is_ok());
        assert_eq!(polls.count(), POLL_INTERVAL as usize - 1);
    }

    #[test]
    fn a_past_deadline_stops_the_operation() {
        let control = Control::new(Limits::default().with_deadline(Instant::now()));
        assert_eq!(control.check(), Err(Interruption::DeadlineExceeded.into()));
        let generous = Control::new(Limits::default().with_timeout(Duration::MAX));
        assert!(generous.check().is_ok());
    }
}
