/* @vitest-environment jsdom */
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import SnapWork from './SnapWork';
import { stopCamera } from './sharedCamera';

let stop;
let media;
beforeEach(() => {
  stop = vi.fn();
  media = { getTracks: () => [{ stop }] };
  vi.stubGlobal('navigator', { ...navigator, mediaDevices: { getUserMedia: vi.fn().mockResolvedValue(media) } });
});
afterEach(() => { cleanup(); stopCamera(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it('opens the camera as soon as the step appears so one press takes the photo', async () => {
  const draw = vi.fn();
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage: draw });
  vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation((done) => done(new Blob(['synthetic'], { type: 'image/jpeg' })));
  const makePreview = vi.fn().mockReturnValue('blob:work-preview');
  const revokePreview = vi.fn();
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = makePreview;
    static revokeObjectURL = revokePreview;
  });
  const onSnap = vi.fn().mockResolvedValue(true);
  const { unmount } = render(<SnapWork onSnap={onSnap} label="Photo of all 3" />);
  const video = screen.getByLabelText('Camera');
  await waitFor(() => expect(video.srcObject).toBe(media));
  expect(screen.getByRole('button', { name: /Opening the camera/ }).disabled).toBe(true);
  Object.defineProperties(video, { videoWidth: { value: 1920 }, videoHeight: { value: 1080 } });
  fireEvent.loadedData(video);
  fireEvent.click(screen.getByRole('button', { name: /Photo of all 3/ }));
  expect((await screen.findByAltText('The photo you took')).getAttribute('src')).toBe('blob:work-preview');
  expect(makePreview).toHaveBeenCalledWith(expect.any(Blob));
  expect(draw).toHaveBeenCalledWith(video, 0, 0, 1920, 1080);
  await waitFor(() => expect(onSnap).toHaveBeenCalledOnce(), { timeout: 3000 });
  expect(onSnap.mock.calls[0][0].type).toBe('image/jpeg');
  expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledOnce();
  unmount();
  expect(revokePreview).toHaveBeenCalledWith('blob:work-preview');
});

it('keeps the camera on for the next photo step instead of starting it again', async () => {
  const first = render(<SnapWork onSnap={vi.fn()} />);
  await waitFor(() => expect(screen.getByLabelText('Camera').srcObject).toBe(media));
  first.unmount();
  expect(stop).not.toHaveBeenCalled();
  render(<SnapWork onSnap={vi.fn()} />);
  await waitFor(() => expect(screen.getByLabelText('Camera').srcObject).toBe(media));
  expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledOnce();
});

it('turns the camera off on request and back on with the photo button', async () => {
  render(<SnapWork onSnap={vi.fn()} />);
  await waitFor(() => expect(screen.getByLabelText('Camera').srcObject).toBe(media));
  fireEvent.click(screen.getByRole('button', { name: 'Turn the camera off' }));
  expect(screen.queryByLabelText('Camera')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Photo of my work' }));
  await waitFor(() => expect(screen.getByLabelText('Camera').srcObject).toBe(media));
});

it('waits for the tutor to finish reading before the camera covers the text', async () => {
  const view = render(<SnapWork onSnap={vi.fn()} holdCamera />);
  expect(screen.queryByLabelText('Camera')).toBeNull();
  expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled();
  expect(screen.getByRole('button', { name: 'Photo of my work' })).toBeTruthy();
  view.rerender(<SnapWork onSnap={vi.fn()} holdCamera={false} />);
  await waitFor(() => expect(screen.getByLabelText('Camera').srcObject).toBe(media));
});

it('finds and locks the focus when Focus is pressed, and says so', async () => {
  const track = { stop, label: 'Desk camera', getCapabilities: () => ({ focusMode: ['continuous', 'single-shot'] }), applyConstraints: vi.fn().mockResolvedValue(undefined) };
  media = { getTracks: () => [track], getVideoTracks: () => [track] };
  navigator.mediaDevices.getUserMedia.mockResolvedValue(media);
  render(<SnapWork onSnap={vi.fn()} />);
  const video = screen.getByLabelText('Camera');
  await waitFor(() => expect(video.srcObject).toBe(media));
  Object.defineProperties(video, { videoWidth: { value: 1920 }, videoHeight: { value: 1080 } });
  fireEvent.loadedData(video);
  fireEvent.click(screen.getByRole('button', { name: 'Find the focus and lock it' }));
  expect(screen.getByText('Finding the sharpest focus…')).toBeTruthy();
  expect(track.applyConstraints).toHaveBeenCalledWith({ advanced: [{ focusMode: 'single-shot' }] });
  expect(await screen.findByText(/Focus locked/, {}, { timeout: 3000 })).toBeTruthy();
});
