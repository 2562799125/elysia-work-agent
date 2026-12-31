'use strict';
const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('electronAPI', {
  isElectron: true,
  pickFolder: () => ipcRenderer.invoke('dialog:pick-folder'),
  getHubToken: () => ipcRenderer.invoke('env:get-hub-token'),
  showNotification: (title, body) => ipcRenderer.send('notify:show', { title: String(title || ''), body: String(body || '') }),
  openExternal: (url) => ipcRenderer.invoke('shell:open-external', String(url || '')),
  getAppInfo: () => ipcRenderer.invoke('app:info')
});
