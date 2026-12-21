let stream;
let recorder;
let chunks;

async function start(streamId) {
  stream = await navigator.mediaDevices.getUserMedia({
    audio: {mandatory: {chromeMediaSource: 'tab', chromeMediaSourceId: streamId}},
    video: false,
  });
  recorder = new MediaRecorder(stream, {mimeType: 'audio/webm;codecs=opus'});
  chunks = [];
  recorder.ondataavailable = ({data}) => { if (data.size) chunks.push(data); };
  recorder.start(300);
  return {};
}

async function stop() {
  try {
    await new Promise((resolve, reject) => {
      recorder.onstop = resolve;
      recorder.onerror = (event) => reject(event.error);
      recorder.stop();
    });
  } finally {
    stream.getTracks().forEach((track) => track.stop());
  }
  const blob = new Blob(chunks, {type: recorder.mimeType});
  const data = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = reject;
    reader.readAsDataURL(blob);
  });
  return {base64: data.split(',')[1]};
}

chrome.runtime.onMessage.addListener((message, _sender, respond) => {
  if (message.to !== 'recorder') return false;
  const task = message.command === 'start' ? start(message.streamId) : stop();
  task.then(respond, (error) => respond({error: String(error)}));
  return true;
});
