import type { ArtifactKind } from '../types';

export const errorMessage = (error: unknown) =>
  error instanceof Error ? error.message : 'The saved entry could not be loaded. Please try again.';
export const date = (value: string) =>
  new Date(value).toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' });
export const artifactLabels: Record<ArtifactKind, string> = {
  commit: 'commit',
  pull_request: 'pull request',
  ticket: 'ticket',
  document: 'document',
  email: 'email',
};
