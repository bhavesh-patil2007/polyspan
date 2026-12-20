import { contextBridge, ipcRenderer } from "electron";
import type { JobEventsEvent } from "../../../contracts/ipc.generated.ts";
import { bridge } from "./bridge.ts";

contextBridge.exposeInMainWorld("polyspan", bridge(
  (channel, ...args) => ipcRenderer.invoke(channel, ...args),
  callback => {
    const listener = (_event: Electron.IpcRendererEvent, event: JobEventsEvent) => callback(event);
    ipcRenderer.on("jobs:event", listener);
    return () => ipcRenderer.removeListener("jobs:event", listener);
  },
));
