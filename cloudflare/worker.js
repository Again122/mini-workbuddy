const API_PREFIX = "/api/";

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (url.pathname.startsWith(API_PREFIX)) {
      if (!env.BACKEND_ORIGIN) {
        return new Response(
          JSON.stringify({ error: { type: "backend_unconfigured", message: "BACKEND_ORIGIN is not configured" } }),
          { status: 503, headers: { "content-type": "application/json; charset=utf-8" } },
        );
      }

      const backendUrl = new URL(url.pathname + url.search, env.BACKEND_ORIGIN);
      const headers = new Headers(request.headers);
      headers.delete("host");
      const init = {
        method: request.method,
        headers,
        redirect: "manual",
      };
      if (request.method !== "GET" && request.method !== "HEAD") {
        init.body = request.body;
      }

      try {
        return await fetch(new Request(backendUrl.toString(), init));
      } catch (error) {
        return new Response(
          JSON.stringify({ error: { type: "backend_unreachable", message: String(error) } }),
          { status: 502, headers: { "content-type": "application/json; charset=utf-8" } },
        );
      }
    }

    return env.ASSETS.fetch(request);
  },
};