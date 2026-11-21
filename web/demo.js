const video = document.querySelector('#sample');
const playButton = document.querySelector('#jump');
const errorMessage = document.querySelector('#playback-error');

playButton.addEventListener('click', async () => {
  errorMessage.hidden = true;
  video.currentTime = 2.05;
  try {
    await video.play();
  } catch {
    errorMessage.hidden = false;
  }
});
