"use strict";
const { contextBridge, ipcRenderer } = require("electron");
contextBridge.exposeInMainWorld("shell", { theme: (name) => ipcRenderer.send("theme", String(name)) });
