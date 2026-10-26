import React, { createContext, useContext, useEffect, useState } from "react";
import { currentToken } from "@/context/AuthContext";
import { DEFAULT_BASE, normaliseBase, photoSrc } from "../api.js";

const EvidenceApiContext = createContext(DEFAULT_BASE);

export function EvidenceImageProvider({ baseUrl, children }) {
  return <EvidenceApiContext.Provider value={baseUrl}>{children}</EvidenceApiContext.Provider>;
}

/** A token belongs only to the configured API origin and path, never a photo host. */
export function isApiEvidenceUrl(src, baseUrl, location = window.location.href) {
  try {
    const source = new URL(src, location);
    const api = new URL(`${normaliseBase(baseUrl)}/api/v1/`, location);
    return ["https:", "http:"].includes(source.protocol)
      && !source.username && !source.password
      && source.origin === api.origin && source.pathname.startsWith(api.pathname);
  } catch {
    return false;
  }
}

/** Load protected evidence as a blob; public photo URLs retain normal img behavior. */
export default function EvidenceImage({ src, baseUrl, alt = "", ...props }) {
  const inheritedBase = useContext(EvidenceApiContext);
  const apiBase = baseUrl ?? inheritedBase;
  const source = photoSrc(apiBase, src);
  const protectedSource = isApiEvidenceUrl(source, apiBase);
  const token = protectedSource ? currentToken() : null;
  const [loaded, setLoaded] = useState(null);

  useEffect(() => {
    if (!protectedSource || !source) return undefined;
    const controller = new AbortController();
    let active = true;
    let objectUrl;
    async function load() {
      try {
        if (!token) throw new Error("Sign in to view this photograph.");
        const response = await fetch(source, {
          headers: { Authorization: `Bearer ${token}` },
          signal: controller.signal,
          redirect: "error",
          credentials: "omit",
          cache: "no-store",
        });
        if (!response.ok) throw new Error(`Photograph unavailable (${response.status}).`);
        const blob = await response.blob();
        if (!active) return;
        objectUrl = URL.createObjectURL(blob);
        setLoaded({ source, token, url: objectUrl });
      } catch (error) {
        if (active && error.name !== "AbortError") {
          setLoaded({ source, token, error: error.message || "Photograph unavailable." });
        }
      }
    }
    load();
    return () => {
      active = false;
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [protectedSource, source, token]);

  if (!protectedSource) return <img {...props} src={source || undefined} alt={alt} />;
  const current = loaded?.source === source && loaded?.token === token ? loaded : null;
  if (current?.error) {
    return <span role="img" aria-label={alt || "Photograph unavailable"}
      title={current.error} className={props.className} style={props.style}>Photograph unavailable</span>;
  }
  return <img {...props} src={current?.url} alt={alt} aria-busy={!current?.url} />;
}
