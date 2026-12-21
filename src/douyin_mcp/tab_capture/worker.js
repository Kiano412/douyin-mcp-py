let authorization;
let state = {phase: 'idle'};

chrome.action.onClicked.addListener(async (tab) => {
  if (!authorization || authorization.expires < Date.now() || !tab.url) return;
  const url = new URL(tab.url);
  if (url.origin !== 'https://www.douyin.com' || url.pathname !== authorization.path) return;
  authorization = undefined;
  state = {phase: 'starting'};
  try {
    await chrome.offscreen.createDocument({
      url: 'recorder.html',
      reasons: ['USER_MEDIA'],
      justification: 'Record the requested Douyin video from its selected tab.',
    });
    const streamId = await chrome.tabCapture.getMediaStreamId({targetTabId: tab.id});
    const result = await chrome.runtime.sendMessage({to: 'recorder', command: 'start', streamId});
    if (result.error) throw new Error(result.error);
    state = {phase: 'recording'};
  } catch (error) {
    state = {phase: 'error', error: String(error)};
  }
});

self.recorder = {
  arm: (workId) => {
    if (!/^\d{1,22}$/.test(workId) || state.phase !== 'idle') throw new Error('Invalid recording target');
    authorization = {path: `/video/${workId}`, expires: Date.now() + 15000};
  },
  status: () => state,
  stop: async () => {
    if (!(await chrome.offscreen.hasDocument())) throw new Error('Recording did not start');
    const result = await chrome.runtime.sendMessage({to: 'recorder', command: 'stop'});
    state = {phase: 'stopped'};
    if (result.error) throw new Error(result.error);
    return result.base64;
  },
  close: async () => {
    authorization = undefined;
    if (await chrome.offscreen.hasDocument()) await chrome.offscreen.closeDocument();
  },
};
