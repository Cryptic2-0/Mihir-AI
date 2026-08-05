import { useEffect, useState } from "react";

/** Registration marks; the design system draws them from `.blueprint > .corner`. */
export function Corners() {
  return (
    <>
      <i className="corner tl" />
      <i className="corner tr" />
      <i className="corner bl" />
      <i className="corner br" />
    </>
  );
}

export function UrlLine({ url }) {
  return (
    <div className="url">
      <a href={url} target="_blank" rel="noreferrer">
        {url}
      </a>
    </div>
  );
}

export function ImageFrame({ src, alt }) {
  return (
    <div className="frame duotone">
      <img src={src} alt={alt} />
    </div>
  );
}

export function Empty({ children }) {
  return <div className="frame-empty">{children}</div>;
}

/**
 * Object URLs for the picked files, revoked when the selection changes.
 *
 * The check page never sends the query image to the server, so the only
 * preview available is the local one; the upload page uses it too, so a
 * thumbnail is on screen before the API has answered.
 */
export function usePreviews(files) {
  const [urls, setUrls] = useState([]);

  useEffect(() => {
    const made = files.map((file) => URL.createObjectURL(file));
    setUrls(made);
    return () => made.forEach((url) => URL.revokeObjectURL(url));
  }, [files]);

  // On the render that follows a new selection `urls` is still the old array,
  // so callers index into it defensively.
  return urls;
}
