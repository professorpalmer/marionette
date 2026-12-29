//! Microphone capture for dictation (React `captureMicrophone` in `lib/dictationEngine.ts`): the
//! default input device as 16 kHz mono signed 16-bit PCM.
//!
//! macOS: an AudioToolbox input queue (`AudioQueueNewInput`) through plain FFI, so the crate needs
//! no new dependency. The queue converts the device format to 16 kHz mono. The microphone
//! permission comes from `AVCaptureDevice authorizationStatusForMediaType:`. A denied or restricted
//! permission is the React `mic_denied` error. An undecided one lets the queue start, and macOS asks
//! the user.
//!
//! Linux and Windows: `rune::AudioInputStream` (PulseAudio or ALSA, WASAPI) at the same rate.
//!
//! A parity run (`MARIONETTE_FIXTURES` set) never opens a device: [`Capture`] then gives silence
//! at the real rate, so no state records audio.

use std::sync::{Arc, Mutex};
use std::time::Instant;

/// The sample rate of the PCM that dictation sends (`SAMPLE_RATE`).
pub const SAMPLE_RATE: usize = 16_000;

/// React `MICROPHONE_LOST_MESSAGE`.
pub const MICROPHONE_LOST_MESSAGE: &str = "The microphone was disconnected. Dictation stopped.";

#[cfg(any(target_os = "macos", test))]
/// A queue that sends no buffer for this long has lost its device.
const LOST_AFTER: std::time::Duration = std::time::Duration::from_secs(2);

#[cfg(any(target_os = "macos", test))]
/// React `onLost` (the track `ended` event): after the first buffer, the queue stopped running or
/// sent no buffer for [`LOST_AFTER`]. Before the first buffer, macOS can still show its
/// permission prompt, so a gap then is no loss.
fn is_lost(running: bool, first_buffer: bool, gap: std::time::Duration) -> bool {
    first_buffer && (!running || gap >= LOST_AFTER)
}

/// React `MICROPHONE_DENIED_MESSAGE`.
pub const MICROPHONE_DENIED_MESSAGE: &str =
    "Microphone access is off for Marionette. Turn it on in System Settings > Privacy & Security > Microphone.";

/// A start that failed, as the React `DictationError` codes `mic_denied` and `mic_unavailable`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct OpenError {
    pub message: String,
    pub denied: bool,
}

/// An open microphone. Samples collect until [`Capture::take`] reads them. Drop stops it.
pub struct Capture {
    kind: Kind,
}

enum Kind {
    /// The silent stand-in of a parity run: `produced` samples so far since `start`.
    Silent { start: Instant, produced: usize },
    /// The input queue. It records into `samples` until the capture drops.
    #[cfg(target_os = "macos")]
    Queue { queue: mac::Queue, samples: Arc<Mutex<Vec<i16>>> },
    /// The stream of Linux and Windows. It records into `samples` until the capture drops.
    #[cfg(any(not(target_os = "macos"), test))]
    #[cfg_attr(target_os = "macos", allow(dead_code))]
    Stream { stream: rune::AudioInputStream, samples: Arc<Mutex<Vec<i16>>> },
}

/// One sample as 16-bit PCM (React `floatTo16BitPcm`).
#[cfg(any(not(target_os = "macos"), test))]
fn pcm16(sample: f32) -> i16 {
    let s = sample.clamp(-1.0, 1.0);
    (if s < 0.0 { s * 32768.0 } else { s * 32767.0 }) as i16
}

/// The stream of the default device, with a callback that collects its samples.
#[cfg(any(not(target_os = "macos"), test))]
fn stream_config(samples: Arc<Mutex<Vec<i16>>>) -> rune::AudioInputConfig {
    rune::AudioInputConfig::new(SAMPLE_RATE as u32, 1).on_samples(move |chunk: &[f32]| {
        samples.lock().unwrap_or_else(|e| e.into_inner()).extend(chunk.iter().map(|s| pcm16(*s)));
    })
}

impl Capture {
    /// Opens the default microphone.
    pub fn open() -> Result<Capture, OpenError> {
        if std::env::var_os("MARIONETTE_FIXTURES").is_some() {
            return Ok(Capture { kind: Kind::Silent { start: Instant::now(), produced: 0 } });
        }
        #[cfg(target_os = "macos")]
        {
            let samples = Arc::new(Mutex::new(Vec::new()));
            let queue = mac::Queue::open(samples.clone())?;
            Ok(Capture { kind: Kind::Queue { queue, samples } })
        }
        #[cfg(not(target_os = "macos"))]
        {
            let samples = Arc::new(Mutex::new(Vec::new()));
            match rune::AudioInputStream::open(stream_config(samples.clone())) {
                Ok(stream) => Ok(Capture { kind: Kind::Stream { stream, samples } }),
                Err(rune::AudioInputError::PermissionDenied(_)) => Err(OpenError {
                    message: "Microphone access is off for Marionette. Turn it on in the privacy settings of this computer.".into(),
                    denied: true,
                }),
                Err(e) => {
                    eprintln!("marionette: microphone: {e}");
                    Err(OpenError { message: "This window cannot open a microphone.".into(), denied: false })
                }
            }
        }
    }

    /// Did the device go away (React `mic_lost`)? The silent stand-in never loses it.
    pub fn lost(&self) -> bool {
        match &self.kind {
            Kind::Silent { .. } => false,
            #[cfg(target_os = "macos")]
            Kind::Queue { queue, .. } => {
                let (running, first, gap) = queue.health();
                is_lost(running, first, gap)
            }
            #[cfg(any(not(target_os = "macos"), test))]
            Kind::Stream { stream, .. } => !stream.is_running(),
        }
    }

    /// Did the user refuse the microphone at the prompt that macOS showed for the open queue?
    pub fn denied(&self) -> bool {
        match &self.kind {
            #[cfg(target_os = "macos")]
            Kind::Queue { .. } => matches!(mac::authorization(), 1 | 2),
            _ => false,
        }
    }

    /// The samples since the last call.
    pub fn take(&mut self) -> Vec<i16> {
        match &mut self.kind {
            Kind::Silent { start, produced } => {
                let due = (start.elapsed().as_secs_f64() * SAMPLE_RATE as f64) as usize;
                let n = due.saturating_sub(*produced);
                *produced = due;
                vec![0; n]
            }
            #[cfg(target_os = "macos")]
            Kind::Queue { samples, .. } => std::mem::take(&mut *samples.lock().unwrap_or_else(|e| e.into_inner())),
            #[cfg(any(not(target_os = "macos"), test))]
            Kind::Stream { samples, .. } => std::mem::take(&mut *samples.lock().unwrap_or_else(|e| e.into_inner())),
        }
    }
}

/// The microphone permission of this process, as Electron `getMediaAccessStatus("microphone")`:
/// `not-determined`, `restricted`, `denied` or `granted`. Off macOS it is `granted`, as Electron.
/// It only reads the state. It never shows a prompt.
pub fn permission() -> &'static str {
    #[cfg(target_os = "macos")]
    {
        match mac::authorization() {
            1 => "restricted",
            2 => "denied",
            3 => "granted",
            _ => "not-determined",
        }
    }
    #[cfg(not(target_os = "macos"))]
    {
        "granted"
    }
}

/// Asks the OS for the microphone (`AVCaptureDevice requestAccessForMediaType:completionHandler:`,
/// as Electron `askForMediaAccess`). macOS shows its prompt only when the state is
/// `not-determined`. The call blocks until the user answers, so call it off the UI thread. Off
/// macOS it gives true.
pub fn request_permission() -> bool {
    #[cfg(target_os = "macos")]
    {
        mac::request_access()
    }
    #[cfg(not(target_os = "macos"))]
    {
        true
    }
}

/// `pcmLevel`: the loudness of a chunk, 0 to 1. Speech at a normal distance is about 0.3 to 0.8.
pub fn level(chunk: &[i16]) -> f32 {
    if chunk.is_empty() {
        return 0.0;
    }
    let sum: f64 = chunk.iter().map(|&s| f64::from(s) * f64::from(s)).sum();
    let rms = (sum / chunk.len() as f64).sqrt() / 32768.0;
    (rms * 8.0).min(1.0) as f32
}

/// `pcm16ToBase64`: the samples as little-endian bytes in base64.
pub fn pcm16_base64(samples: &[i16]) -> String {
    const ABC: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let bytes: Vec<u8> = samples.iter().flat_map(|s| s.to_le_bytes()).collect();
    let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let b = [chunk[0], *chunk.get(1).unwrap_or(&0), *chunk.get(2).unwrap_or(&0)];
        let n = (u32::from(b[0]) << 16) | (u32::from(b[1]) << 8) | u32::from(b[2]);
        out.push(ABC[(n >> 18) as usize & 63] as char);
        out.push(ABC[(n >> 12) as usize & 63] as char);
        out.push(if chunk.len() > 1 { ABC[(n >> 6) as usize & 63] as char } else { '=' });
        out.push(if chunk.len() > 2 { ABC[n as usize & 63] as char } else { '=' });
    }
    out
}

#[cfg(target_os = "macos")]
mod mac {
    use super::{MICROPHONE_DENIED_MESSAGE, OpenError};
    use std::ffi::{c_char, c_void};
    use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
    use std::sync::{Arc, Mutex};

    type OsStatus = i32;
    type QueueRef = *mut c_void;

    #[repr(C)]
    struct StreamDescription {
        sample_rate: f64,
        format_id: u32,
        format_flags: u32,
        bytes_per_packet: u32,
        frames_per_packet: u32,
        bytes_per_frame: u32,
        channels_per_frame: u32,
        bits_per_channel: u32,
        reserved: u32,
    }

    #[repr(C)]
    struct QueueBuffer {
        capacity: u32,
        data: *mut c_void,
        byte_size: u32,
        user_data: *mut c_void,
        packet_description_capacity: u32,
        packet_descriptions: *mut c_void,
        packet_description_count: u32,
    }

    type InputCallback = extern "C" fn(*mut c_void, QueueRef, *mut QueueBuffer, *const c_void, u32, *const c_void);

    #[link(name = "AudioToolbox", kind = "framework")]
    unsafe extern "C" {
        fn AudioQueueNewInput(
            format: *const StreamDescription,
            callback: InputCallback,
            user: *mut c_void,
            run_loop: *const c_void,
            run_loop_mode: *const c_void,
            flags: u32,
            out: *mut QueueRef,
        ) -> OsStatus;
        fn AudioQueueAllocateBuffer(q: QueueRef, size: u32, out: *mut *mut QueueBuffer) -> OsStatus;
        fn AudioQueueEnqueueBuffer(q: QueueRef, b: *mut QueueBuffer, n: u32, d: *const c_void) -> OsStatus;
        fn AudioQueueStart(q: QueueRef, at: *const c_void) -> OsStatus;
        fn AudioQueueStop(q: QueueRef, immediate: u8) -> OsStatus;
        fn AudioQueueDispose(q: QueueRef, immediate: u8) -> OsStatus;
        fn AudioQueueGetProperty(q: QueueRef, id: u32, data: *mut c_void, size: *mut u32) -> OsStatus;
    }

    /// `kAudioQueueProperty_IsRunning`.
    const IS_RUNNING: u32 = u32::from_be_bytes(*b"aqrn");

    #[link(name = "AVFoundation", kind = "framework")]
    unsafe extern "C" {
        static AVMediaTypeAudio: *const c_void;
    }

    #[link(name = "objc")]
    unsafe extern "C" {
        fn objc_getClass(name: *const c_char) -> *const c_void;
        fn sel_registerName(name: *const c_char) -> *const c_void;
        fn objc_msgSend();
    }

    /// `AVAuthorizationStatus`: 0 not decided, 1 restricted, 2 denied, 3 authorized.
    pub fn authorization() -> isize {
        // SAFETY: a class method call with the prototype that the selector has
        // (`+ (AVAuthorizationStatus)authorizationStatusForMediaType:(AVMediaType)`).
        unsafe {
            let class = objc_getClass(c"AVCaptureDevice".as_ptr());
            if class.is_null() {
                return 0;
            }
            let sel = sel_registerName(c"authorizationStatusForMediaType:".as_ptr());
            let send: extern "C" fn(*const c_void, *const c_void, *const c_void) -> isize = std::mem::transmute(objc_msgSend as *const ());
            send(class, sel, AVMediaTypeAudio)
        }
    }

    /// The layout of a global Objective-C block with no capture (`Block_literal_1`).
    #[repr(C)]
    struct Block {
        isa: *const c_void,
        flags: i32,
        reserved: i32,
        invoke: extern "C" fn(*const Block, u8),
        descriptor: *const BlockDescriptor,
    }

    #[repr(C)]
    struct BlockDescriptor {
        reserved: usize,
        size: usize,
    }

    /// `BLOCK_IS_GLOBAL`: the runtime never copies or frees the block.
    const BLOCK_IS_GLOBAL: i32 = 1 << 28;

    unsafe extern "C" {
        static _NSConcreteGlobalBlock: c_void;
    }

    /// The answer of the one request in flight. A second request waits for the first.
    static ANSWER: Mutex<Option<std::sync::mpsc::Sender<bool>>> = Mutex::new(None);
    static ASKING: Mutex<()> = Mutex::new(());

    extern "C" fn on_answer(_: *const Block, granted: u8) {
        if let Some(tx) = ANSWER.lock().unwrap_or_else(|e| e.into_inner()).take() {
            let _ = tx.send(granted != 0);
        }
    }

    /// `+[AVCaptureDevice requestAccessForMediaType:completionHandler:]` for audio. Blocks until
    /// the handler runs.
    pub fn request_access() -> bool {
        let _one = ASKING.lock().unwrap_or_else(|e| e.into_inner());
        let (tx, rx) = std::sync::mpsc::channel();
        *ANSWER.lock().unwrap_or_else(|e| e.into_inner()) = Some(tx);
        static DESCRIPTOR: BlockDescriptor = BlockDescriptor { reserved: 0, size: std::mem::size_of::<Block>() };
        // The block lives for the rest of the process: a global block is never freed.
        let block: &'static Block = Box::leak(Box::new(Block {
            // The address of the runtime class symbol of global blocks.
            isa: std::ptr::addr_of!(_NSConcreteGlobalBlock),
            flags: BLOCK_IS_GLOBAL,
            reserved: 0,
            invoke: on_answer,
            descriptor: &DESCRIPTOR,
        }));
        // SAFETY: a class method call with the prototype of the selector
        // (`+ (void)requestAccessForMediaType:(AVMediaType)completionHandler:(void (^)(BOOL))`).
        unsafe {
            let class = objc_getClass(c"AVCaptureDevice".as_ptr());
            if class.is_null() {
                return false;
            }
            let sel = sel_registerName(c"requestAccessForMediaType:completionHandler:".as_ptr());
            let send: extern "C" fn(*const c_void, *const c_void, *const c_void, *const Block) = std::mem::transmute(objc_msgSend as *const ());
            send(class, sel, AVMediaTypeAudio, block);
        }
        rx.recv().unwrap_or(false)
    }

    /// 2048 frames: 128 ms at 16 kHz, as the React script processor.
    const FRAMES: u32 = 2048;
    const BUFFERS: usize = 3;

    struct Inner {
        samples: Arc<Mutex<Vec<i16>>>,
        running: AtomicBool,
        /// The time of the last buffer, in ms after `start` (0: no buffer yet).
        last_buffer_ms: AtomicU64,
        start: std::time::Instant,
    }

    pub struct Queue {
        queue: QueueRef,
        inner: *mut Inner,
    }

    extern "C" fn on_input(user: *mut c_void, q: QueueRef, buffer: *mut QueueBuffer, _: *const c_void, _: u32, _: *const c_void) {
        // SAFETY: `user` is the `Inner` that `Queue` owns until after `AudioQueueDispose`, and
        // `buffer` is a buffer of this queue with `byte_size` bytes of 16-bit samples.
        unsafe {
            let inner = &*(user as *const Inner);
            let at = (inner.start.elapsed().as_millis() as u64).max(1);
            inner.last_buffer_ms.store(at, Ordering::Release);
            let b = &*buffer;
            let n = b.byte_size as usize / 2;
            if n > 0 {
                let chunk = std::slice::from_raw_parts(b.data as *const i16, n);
                inner.samples.lock().unwrap_or_else(|e| e.into_inner()).extend_from_slice(chunk);
            }
            if inner.running.load(Ordering::Acquire) {
                AudioQueueEnqueueBuffer(q, buffer, 0, std::ptr::null());
            }
        }
    }

    impl Queue {
        pub fn open(samples: Arc<Mutex<Vec<i16>>>) -> Result<Queue, OpenError> {
            if matches!(authorization(), 1 | 2) {
                return Err(OpenError { message: MICROPHONE_DENIED_MESSAGE.into(), denied: true });
            }
            let format = StreamDescription {
                sample_rate: super::SAMPLE_RATE as f64,
                format_id: u32::from_be_bytes(*b"lpcm"),
                // Signed integer, packed.
                format_flags: 4 | 8,
                bytes_per_packet: 2,
                frames_per_packet: 1,
                bytes_per_frame: 2,
                channels_per_frame: 1,
                bits_per_channel: 16,
                reserved: 0,
            };
            let inner = Box::into_raw(Box::new(Inner {
                samples,
                running: AtomicBool::new(true),
                last_buffer_ms: AtomicU64::new(0),
                start: std::time::Instant::now(),
            }));
            let fail = |inner: *mut Inner, what: &str, status: OsStatus| {
                // SAFETY: the box is not shared yet (no queue runs).
                drop(unsafe { Box::from_raw(inner) });
                Err(OpenError { message: format!("The microphone did not open: {what} ({status})."), denied: false })
            };
            let mut queue: QueueRef = std::ptr::null_mut();
            // SAFETY: a valid format, a callback with the AudioToolbox prototype and an out pointer.
            let status = unsafe {
                AudioQueueNewInput(&format, on_input, inner as *mut c_void, std::ptr::null(), std::ptr::null(), 0, &mut queue)
            };
            if status != 0 || queue.is_null() {
                return fail(inner, "no input queue", status);
            }
            let me = Queue { queue, inner };
            for _ in 0..BUFFERS {
                let mut buffer: *mut QueueBuffer = std::ptr::null_mut();
                // SAFETY: `queue` is a live queue of this struct.
                let status = unsafe { AudioQueueAllocateBuffer(me.queue, FRAMES * 2, &mut buffer) };
                if status != 0 {
                    drop(me);
                    return Err(OpenError { message: format!("The microphone did not open: no buffer ({status})."), denied: false });
                }
                // SAFETY: `buffer` belongs to `queue`.
                unsafe { AudioQueueEnqueueBuffer(me.queue, buffer, 0, std::ptr::null()) };
            }
            // SAFETY: `queue` is a live queue.
            let status = unsafe { AudioQueueStart(me.queue, std::ptr::null()) };
            if status != 0 {
                drop(me);
                return Err(OpenError { message: format!("The microphone did not open: the device did not start ({status})."), denied: false });
            }
            Ok(me)
        }
    }

    impl Queue {
        /// Is the queue running, did a buffer come, and how long since the last one?
        pub fn health(&self) -> (bool, bool, std::time::Duration) {
            let mut running: u32 = 1;
            let mut size = std::mem::size_of::<u32>() as u32;
            // SAFETY: `queue` is live, and the out pointer holds a `u32` of `size` bytes.
            let status = unsafe { AudioQueueGetProperty(self.queue, IS_RUNNING, (&mut running as *mut u32).cast(), &mut size) };
            // SAFETY: the `Inner` lives as long as the queue.
            let inner = unsafe { &*self.inner };
            let last = inner.last_buffer_ms.load(Ordering::Acquire);
            let gap = inner.start.elapsed().saturating_sub(std::time::Duration::from_millis(last));
            (status != 0 || running != 0, last != 0, gap)
        }
    }

    impl Drop for Queue {
        fn drop(&mut self) {
            // SAFETY: the queue stops and is disposed of before the `Inner` that its callback
            // reads goes away.
            unsafe {
                (*self.inner).running.store(false, Ordering::Release);
                AudioQueueStop(self.queue, 1);
                AudioQueueDispose(self.queue, 1);
                drop(Box::from_raw(self.inner));
            }
        }
    }

    // SAFETY: the queue handle and the `Inner` pointer are used from one thread at a time (the
    // app poll) besides the AudioToolbox callback, which only reads the `Inner` behind a mutex.
    unsafe impl Send for Queue {}
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_stream_gives_its_samples_as_pcm_once_and_reports_its_end() {
        let samples = Arc::new(Mutex::new(Vec::new()));
        let (stream, feeder) = rune::AudioInputStream::open_synthetic(stream_config(samples.clone())).unwrap();
        let mut capture = Capture { kind: Kind::Stream { stream, samples } };
        feeder.push_samples(&[0.0, 1.0, -1.0, 0.5, 2.0]);
        assert_eq!(capture.take(), [0, 32767, -32768, 16383, 32767]);
        assert_eq!(capture.take(), Vec::<i16>::new());
        assert!(!capture.lost());
        let Kind::Stream { stream, .. } = &capture.kind else { unreachable!() };
        stream.stop();
        assert!(capture.lost());
    }

    #[test]
    fn base64_matches_the_browser() {
        // btoa of the bytes 01 00 ff 7f 00 80 (samples 1, 32767, -32768).
        assert_eq!(pcm16_base64(&[1, 32767, -32768]), "AQD/fwCA");
        assert_eq!(pcm16_base64(&[1]), "AQA=");
        assert_eq!(pcm16_base64(&[]), "");
    }

    /// A live probe of the input queue (`cargo test -p mn-access -- --ignored`): only when this
    /// process already has the microphone permission, so it never asks. It keeps no audio.
    #[cfg(target_os = "macos")]
    #[test]
    #[ignore]
    fn probe_the_queue_gives_16k_samples() {
        let status = mac::authorization();
        eprintln!("microphone authorization: {status}");
        if status != 3 {
            return;
        }
        let samples = Arc::new(Mutex::new(Vec::new()));
        let mut c = Capture { kind: Kind::Queue { queue: mac::Queue::open(samples.clone()).expect("queue"), samples } };
        std::thread::sleep(std::time::Duration::from_millis(1000));
        assert!(!c.lost(), "a running microphone is not lost");
        let n = c.take().len();
        eprintln!("samples in 1 s: {n}");
        assert!((12_000..=20_000).contains(&n), "{n}");
    }

    #[test]
    fn a_queue_is_lost_only_after_its_first_buffer() {
        use std::time::Duration;
        assert!(!is_lost(true, false, Duration::from_secs(30)), "no buffer yet: the permission prompt can be up");
        assert!(!is_lost(false, false, Duration::from_secs(30)));
        assert!(!is_lost(true, true, Duration::from_millis(1900)));
        assert!(is_lost(true, true, Duration::from_secs(2)), "no buffer for 2 s");
        assert!(is_lost(false, true, Duration::ZERO), "the queue stopped");
    }

    #[test]
    fn level_is_zero_for_silence_and_capped() {
        assert_eq!(level(&[0; 64]), 0.0);
        assert_eq!(level(&[i16::MAX; 64]), 1.0);
    }
}
