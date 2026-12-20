import { app, BrowserWindow, dialog, ipcMain, session } from "electron";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { ownsFrame } from "./origin.ts";
import { operations, sidecar } from "./sidecar.ts";

const page = pathToFileURL(join(__dirname, "ui", "index.html")).href;
let mainWindow: BrowserWindow | null = null;
const service = sidecar(resolve(__dirname, "../../.."), event => {
  if (mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.send("jobs:event", event);
});
app.enableSandbox();
app.on("before-quit", () => service.close());
app.on("window-all-closed", () => app.quit());

app.whenReady().then(async () => {
  const isolated = session.fromPartition("polyspan");
  isolated.setPermissionRequestHandler((_contents, _permission, answer) => answer(false));
  isolated.setPermissionCheckHandler(() => false);
  const base = new URL(".", page).href;
  isolated.webRequest.onBeforeRequest(({ url }, done) => {
    const relativePath = url.startsWith(base) ? url.slice(base.length) : "";
    done({
      cancel: !relativePath || !/^(?:[\w-]+\/)*[\w-]+\.(js|html|css|png|woff2)$/.test(relativePath),
    });
  });
  const window = new BrowserWindow({
    title: "Polyspan", width: 1080, height: 760, minWidth: 760, minHeight: 540,
    backgroundColor: "#f5f7fa",
    webPreferences: {
      session: isolated, preload: join(__dirname, "preload.cjs"), contextIsolation: true,
      sandbox: true, nodeIntegration: false, webSecurity: true, webviewTag: false,
    },
  });
  mainWindow = window;
  window.on("closed", () => { if (mainWindow === window) mainWindow = null; });
  window.removeMenu();
  const view = window.webContents;
  view.setWindowOpenHandler(() => ({ action: "deny" }));
  view.on("will-navigate", event => event.preventDefault());
  view.on("will-frame-navigate", event => event.preventDefault());

  for (const method of operations) {
    ipcMain.handle(method, async (event, ...args: unknown[]) => {
      if (!ownsFrame(view, event, page) || args.length !== 1) throw Error("Request denied");
      try {
        return await service.read(method, args[0]);
      } catch {
        throw Error("Data unavailable");
      }
    });
  }

  // Setup paths are intentionally not renderer inputs. The trusted main process owns both dialogs
  // and only forwards the selected path to the typed Python job contract.
  ipcMain.handle("setup.prepare_database", async (event, ...args: unknown[]) => {
    if (!ownsFrame(view, event, page) || args.length !== 0) throw Error("Request denied");
    try {
      return await service.startJob({ kind: "setup.prepare_database", params: {} });
    } catch {
      throw Error("Data unavailable");
    }
  });

  ipcMain.handle("setup.import_installation", async (event, ...args: unknown[]) => {
    if (!ownsFrame(view, event, page) || args.length !== 0) throw Error("Request denied");
    const choice = await dialog.showOpenDialog(window, { properties: ["openDirectory"] });
    const source = choice.filePaths[0];
    if (choice.canceled || !source) return null;
    try {
      return await service.startJob({ kind: "setup.import_installation", params: { source } });
    } catch {
      throw Error("Data unavailable");
    }
  });

  ipcMain.handle("setup.import_client", async (event, ...args: unknown[]) => {
    if (!ownsFrame(view, event, page) || args.length !== 0) throw Error("Request denied");
    const choice = await dialog.showOpenDialog(window, {
      properties: ["openFile"],
      filters: [{ name: "Google OAuth client", extensions: ["json"] }],
    });
    const source = choice.filePaths[0];
    if (choice.canceled || !source) return null;
    try {
      return await service.startJob({ kind: "setup.import_client", params: { source } });
    } catch {
      throw Error("Data unavailable");
    }
  });

  ipcMain.handle("jobs.cancel", async (event, ...args: unknown[]) => {
    if (!ownsFrame(view, event, page) || args.length !== 1) throw Error("Request denied");
    const params = args[0];
    if (!params || typeof params !== "object" || !("job_id" in params) ||
        typeof params.job_id !== "number" || !Number.isSafeInteger(params.job_id) || params.job_id <= 0 ||
        Object.keys(params).length !== 1) throw Error("Request denied");
    try {
      return await service.cancelJob(params.job_id);
    } catch {
      throw Error("Data unavailable");
    }
  });

  await window.loadURL(page);
}).catch(() => app.exit(1));
