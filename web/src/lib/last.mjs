// The last captured request, kept in server memory only (never on disk) so
// /api/count can re-count it exactly for whatever prompt is typed.
// `req.auth` (Claude Code's credentials) is a non-enumerable field of `req`.
export const last = { body: null, req: null, at: 0 };
