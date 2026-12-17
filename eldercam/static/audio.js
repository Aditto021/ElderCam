/* Camera audio starts from a user action and ends when the live tab is left. */
(() => {
  const listen = document.querySelector('#audio-listen');
  const talk = document.querySelector('#audio-talk');
  const player = document.querySelector('#camera-microphone');
  const status = document.querySelector('#audio-status');
  if (!listen || !talk || !player || !status) return;

  let listening = false;
  let speaker = null;
  const message = (text) => { status.textContent = text; };
  const label = (button, text) => { (button.querySelector('span') || button).textContent = text; };

  function stopListening() {
    listening = false;
    listen.setAttribute('aria-pressed', 'false');
    label(listen, 'Listen');
    player.pause();
    player.removeAttribute('src');
    player.load();
  }

  function stopTalking() {
    const active = speaker;
    if (!active) return;
    speaker = null;
    active.socket?.close();
    active.processor?.disconnect();
    active.stream?.getTracks().forEach(track => track.stop());
    active.context?.close().catch(() => {});
    player.muted = false;
    talk.setAttribute('aria-pressed', 'false');
    label(talk, 'Talk');
  }

  function startSpeaker(socket) {
    return new Promise((resolve, reject) => {
      socket.addEventListener('message', event => {
        const result = JSON.parse(event.data);
        if (result.error) {
          reject(new Error(result.error));
          if (speaker?.socket === socket) {
            stopTalking();
            message(result.error);
          }
        } else if (result.sample_rate) {
          resolve(result.sample_rate);
        }
      });
      socket.addEventListener('close', event => {
        const error = event.code === 4401 ? 'Sign in as an administrator to use camera audio.' : 'Camera speaker disconnected.';
        reject(new Error(error));
        if (speaker?.socket === socket) {
          stopTalking();
          message(error);
        }
      });
    });
  }

  listen.addEventListener('click', async () => {
    if (listening) {
      stopListening();
      message(speaker ? 'Microphone on' : '');
      return;
    }
    listening = true;
    listen.setAttribute('aria-pressed', 'true');
    label(listen, 'Stop listening');
    message('Opening camera audio…');
    player.src = '/api/audio/listen';
    try {
      await player.play();
      if (listening) message(speaker ? 'Microphone on · camera audio muted' : 'Listening to the camera');
    } catch (err) {
      if (listening) {
        stopListening();
        message('Camera audio could not start. Check that the camera microphone and main-stream audio are enabled.');
      }
    }
  });

  talk.addEventListener('click', async () => {
    if (speaker) {
      stopTalking();
      message(listening ? 'Listening to the camera' : '');
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia || !window.AudioContext) {
      message('Open ElderCam using localhost or HTTPS to use your microphone.');
      return;
    }

    const active = {};
    speaker = active;
    label(talk, 'Stop talking');
    message('Allow microphone access when your device asks.');
    try {
      active.context = new AudioContext();
      await active.context.resume();
      if (speaker !== active) return;
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
        video: false,
      });
      if (speaker !== active) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      active.stream = stream;
      player.muted = true;
      message('Opening the camera speaker…');
      const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
      active.socket = new WebSocket(`${scheme}://${location.host}/ws/audio/talk`);
      const sampleRate = await startSpeaker(active.socket);
      if (speaker !== active) return;
      await active.context.audioWorklet.addModule('/static/microphone.js');
      if (speaker !== active) return;
      active.processor = new AudioWorkletNode(active.context, 'eldercam-microphone', { processorOptions: { sampleRate } });
      active.processor.port.onmessage = event => {
        if (speaker === active && active.socket.readyState === WebSocket.OPEN && active.socket.bufferedAmount < 3200) {
          active.socket.send(event.data);
        }
      };
      active.context.createMediaStreamSource(stream).connect(active.processor);
      active.processor.connect(active.context.destination);
      await active.context.resume();
      if (speaker !== active) return;
      talk.setAttribute('aria-pressed', 'true');
      message(listening ? 'Microphone on · camera audio muted' : 'Microphone on');
    } catch (err) {
      if (speaker !== active) return;
      stopTalking();
      message(err.name === 'NotAllowedError' ? 'Microphone access was denied. Allow it in your browser and try again.' : err.message);
    }
  });

  function stopAll() {
    stopTalking();
    stopListening();
    message('');
  }
  window.addEventListener('camera-audio-stop', stopAll);
  window.addEventListener('pagehide', stopAll);
  document.addEventListener('visibilitychange', () => { if (document.hidden) stopAll(); });
})();
