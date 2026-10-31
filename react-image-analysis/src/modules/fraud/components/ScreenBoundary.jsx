import { Component } from "react";

import { PageState } from "./ui.jsx";

/**
 * Holds one screen's render crash inside the screen slot, so the nav and the
 * notices above it keep working. It clears itself when `resetKey` changes, so
 * opening another screen after a crash shows that screen, not the fallback.
 */
export default class ScreenBoundary extends Component {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error) {
    console.error("Screen crashed", error);
  }

  componentDidUpdate(prev) {
    if (this.state.failed && prev.resetKey !== this.props.resetKey) this.reset();
  }

  reset = () => this.setState({ failed: false });

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <PageState
        kind="database"
        title="This screen hit an error"
        detail="The rest of the console still works. Open another screen, or reload this one."
        onRetry={this.reset}
      />
    );
  }
}
