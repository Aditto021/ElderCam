const video = document.querySelector('#sample');
const playButton = document.querySelector('#jump');
const errorMessage = document.querySelector('#playback-error');
const sampleUrl = video.querySelector('source').src;

// A local blob supports seeking even when a preview server lacks range requests.
let seekableSample;
async function prepareSample() {
  const response = await fetch(sampleUrl);
  if (!response.ok) throw new Error('Could not load the sample.');
  const objectUrl = URL.createObjectURL(await response.blob());
  window.addEventListener('pagehide', () => URL.revokeObjectURL(objectUrl), { once: true });

  await new Promise((resolve, reject) => {
    const events = new AbortController();
    video.addEventListener('loadedmetadata', () => {
      events.abort();
      resolve();
    }, { signal: events.signal });
    video.addEventListener('error', () => {
      events.abort();
      reject(new Error('Could not decode the sample.'));
    }, { signal: events.signal });
    video.src = objectUrl;
  });
}

playButton.addEventListener('click', async () => {
  errorMessage.hidden = true;
  try {
    seekableSample ??= prepareSample();
    await seekableSample;
    video.currentTime = 2.05;
    await video.play();
  } catch {
    errorMessage.hidden = false;
  }
});
