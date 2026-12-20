import type {
  AppStatusResult,
  JobEventsEvent,
  JobEventsSnapshot,
  JobsStartResult,
  TemplatesListParams,
  TemplatesListResult,
} from "../../../contracts/ipc.generated.ts";

export interface Desktop {
  status(): Promise<AppStatusResult>;
  listTemplates(params: TemplatesListParams): Promise<TemplatesListResult>;
  prepareDatabase(): Promise<JobsStartResult>;
  importInstallation(): Promise<JobsStartResult | null>;
  importClient(): Promise<JobsStartResult | null>;
  cancelJob(jobId: number): Promise<JobEventsSnapshot>;
  onJobEvent(callback: (event: JobEventsEvent) => void): () => void;
}

declare global {
  interface Window { readonly polyspan: Desktop }
}

export function bridge(
  invoke: (channel: string, ...args: unknown[]) => Promise<unknown>,
  subscribe: (callback: (event: JobEventsEvent) => void) => () => void,
): Desktop {
  return Object.freeze({
    status: () => invoke("app.status", {}) as Promise<AppStatusResult>,
    listTemplates: (params: TemplatesListParams) => invoke("templates.list", params) as Promise<TemplatesListResult>,
    prepareDatabase: () => invoke("setup.prepare_database") as Promise<JobsStartResult>,
    importInstallation: () => invoke("setup.import_installation") as Promise<JobsStartResult | null>,
    importClient: () => invoke("setup.import_client") as Promise<JobsStartResult | null>,
    cancelJob: (jobId: number) => invoke("jobs.cancel", { job_id: jobId }) as Promise<JobEventsSnapshot>,
    onJobEvent: (callback: (event: JobEventsEvent) => void) => subscribe(callback),
  });
}
