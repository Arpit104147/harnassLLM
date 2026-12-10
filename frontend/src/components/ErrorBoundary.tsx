import { Component, type ErrorInfo, type ReactNode } from "react";

interface Props {
  title: string;
  children: ReactNode;
}

interface State {
  error: Error | null;
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error(`[harnassLLM ErrorBoundary:${this.props.title}]`, error, info);
  }

  render(): ReactNode {
    if (this.state.error) {
      return (
        <div
          style={{
            padding: 12,
            border: "1px solid var(--err)",
            borderRadius: 8,
            background: "var(--err-subtle)",
            fontSize: 12.5,
          }}
        >
          <div style={{ fontWeight: 600, marginBottom: 4 }}>
            {this.props.title} failed to render
          </div>
          <div className="mono" style={{ fontSize: 11.5, color: "var(--err)" }}>
            {this.state.error.message}
          </div>
          <button
            type="button"
            className="icon-btn"
            style={{ marginTop: 8 }}
            onClick={() => this.setState({ error: null })}
          >
            Retry panel
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}
