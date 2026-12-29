/** The Library narrowed to what a free printer can start; both limits are optional. */
export interface ReadyFilter {
  printer_id: number | null;
  within_s: number | null;
}
