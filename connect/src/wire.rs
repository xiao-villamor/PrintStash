use std::io;

use futures_util::{SinkExt, StreamExt, future::ready};
use tokio::io::{AsyncRead, AsyncWrite, join};
use tokio_tungstenite::{
    WebSocketStream,
    tungstenite::{Bytes, Message, protocol::WebSocketConfig},
};
use tokio_util::io::{CopyToBytes, SinkWriter, StreamReader};

const MAX: usize = 32 * 1024;

pub fn limits() -> WebSocketConfig {
    WebSocketConfig::default()
        .read_buffer_size(4096)
        .write_buffer_size(0)
        .max_write_buffer_size(MAX * 2)
        .max_frame_size(Some(MAX))
        .max_message_size(Some(MAX))
}

// A WebSocket message boundary has no meaning to the inner TLS stream.
// Keep writes backpressured all the way to the socket, without a relay queue.
pub fn stream<T: AsyncRead + AsyncWrite + Unpin>(
    socket: WebSocketStream<T>,
) -> impl AsyncRead + AsyncWrite + Unpin {
    let (writer, reader) = socket.split();
    let reader = reader.map(|message| match message {
        Ok(Message::Binary(data)) if !data.is_empty() => Ok(data),
        _ => Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "invalid relay frame",
        )),
    });
    let writer = writer
        .sink_map_err(io::Error::other)
        .with(|bytes: Bytes| ready(Ok::<_, io::Error>(Message::Binary(bytes))));
    join(
        StreamReader::new(reader),
        SinkWriter::new(CopyToBytes::new(writer)),
    )
}
