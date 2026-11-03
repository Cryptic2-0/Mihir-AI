import { Component } from "react";

import { PageState } from "./ui.jsx";

/**
 * Holds one screen's render crash inside its slot, so what is around it keeps
 * working. State remembers the `resetKey` it failed under and the fallback shows
 * only while the key is still that one, so the first render on a new key is the
 * new screen (a reset in componentDidUpdate would show the fallback once more).
 *
 * The words are a screen's by default. A boundary that holds more than a screen
 * (the console's chrome) passes its own `title` and `detail`, so the panel does
 * not claim the rest of the console still works when nothing else is drawn.
 */
export default class ScreenBoundary extends Component {
  state = { failed: false, failedKey: undefined };

  static getDerivedStateFromError() {
    return { failed: true, failedKey: undefined, caught: true };
  }

  static getDerivedStateFromProps(props, state) {
    // Just caught: remember the key the failure happened under.
    if (state.caught) return { failedKey: props.resetKey, caught: false };
    if (state.failed && state.failedKey !== props.resetKey) return { failed: false };
    return null;
  }

  componentDidCatch(error) {
    console.error("Screen crashed", error);
  }

  reset = () => this.setState({ failed: false });

  render() {
    if (!this.state.failed) return this.props.children;
    const {
      title = "This screen hit an error",
      detail = "The rest of the console still works. Open another screen, or reload this one.",
    } = this.props;
    return <PageState kind="database" title={title} detail={detail} onRetry={this.reset} />;
  }
}
