# PixelBase build plan

PixelBase can publish a single photo through the upload worker, open its post detail page, and show post, follower, and following counts on Profile. The shared navigation opens the composer, and Home is empty pending the feed. [Product roadmap](prd.md)

## 1. Profile post grid and post management

**Implemented and verified.** Profile now loads viewport-sized batches and uses the existing post detail and delete APIs. The next milestone is engagement and following.

### 1.1 Mock up and review the flow

- [x] Show the Posts section alongside the profile settings and counts. Sketch a populated grid as the user scrolls, an empty profile with access to **Create post** through shared navigation, and the loading, offline, retry, processing, and failed states.
- [x] Show the detail page reached from a grid tile, the path back to Profile, and the delete confirmation for published and failed posts. Include what the user sees after confirming or after a request fails.
- [x] Review both widths against the existing navigation and shared styles. Check keyboard focus, readable upload statuses, and space for the mobile navigation. [Frontend design system](frontend-design-system.md)

### 1.2 Build the profile grid

- [x] Add a named list request in `frontend/src/services/posts.js` for `GET /api/v1/users/{username}/posts`. Use the current profile username and the response fields `items` and `next_cursor`. Start loading once the username is available. Reset the list and cancel or ignore stale requests when the account or username changes.
- [x] Render the first page in `ProfilePage.jsx` in API order, newest first. Fill uniform square tiles with the first ready photo's `thumbnail_url` via the existing image URL helper. Link tiles to `#posts/<id>`, give links accessible names, and keep the link usable if the thumbnail fails.
- [x] **Size batches to the grid.** Let `X` be the number of tiles that fit in one screen of the grid. Use the rendered column count, row height and gap, and usable viewport height above the fixed navigation. Round up to a whole row and use at least one row. Recalculate on resize or rotation and keep the loaded posts and cursor. Cap each API request at the existing 50-item limit.
- [x] **Load automatically.** Request `X` posts first. Once the visible thumbnails have started loading and the initial connection check completes, fetch up to `2 × X` additional post records in the background on a regular connection. As the user scrolls within a screen of the end, use an `IntersectionObserver` at the bottom of the grid to trigger the next batch. For example, if a phone fits nine tiles, request nine first and queue up to 18 more. Use the same automatic behavior for keyboard scrolling. [Intersection Observer specification](https://w3c.github.io/IntersectionObserver/)
- [x] **Keep pagination consistent.** Allow one page request at a time. Pass `next_cursor` through unchanged and append unique posts in API order. Recheck the trigger after appending a page so a short first page can still fill the screen. Stop when `next_cursor` is null. Keep the scroll position and keyboard focus stable and announce loading or failure briefly.
- [x] Open the existing composer from shared desktop and mobile navigation. Give first-page failures a retry and only show the empty state after a successful response with zero items.
- [x] Render **Processing** and **Upload failed** for the owner's corresponding entries. Reuse the composer's publication signal to refresh the grid and shared stats while it is open. If the dialog is dismissed during processing, refresh on returning to Profile and provide a **Check status** action for a processing tile. Update the grid and stats once the API reports that the photo is published.

The list and detail APIs already enforce post visibility. The owner list may include processing and failed posts, while another signed-in viewer can only read published posts. The published count can be lower than the number of tiles on the owner's grid. [Post API](../app/posts/router.py) · [Post service](../app/posts/service.py)

### 1.3 Handle slow mobile data and connection drops

- [x] **Prioritize what is on screen.** Reserve tile space with fixed aspect ratios so images can appear independently without shifting the grid. Start visible thumbnails first, then preload thumbnails up to one screen ahead on a regular connection. Keep the rest of the `2 × X` buffer as post records until their tiles get closer. Use WebP thumbnails for the grid and fetch the display-size image when the user opens post detail. [Thumbnail pipeline](../app/posts/media.py) · [HTML lazy loading](https://html.spec.whatwg.org/multipage/urls-and-fetching.html#lazy-loading-attributes)
- [x] **Reduce prefetch on weak connections.** Honor the browser's data-saving signal when available. Also use the load time of the first visible thumbnails as a fallback signal. Start with a 1.5-second threshold and tune it with throttled browser runs. In this mode, load `X` first and request at most `X` more when the end is within half a screen. Defer image requests until a tile is visible or about one row away. Continue fetching when the grid needs more records to fill the visible area, even if an image is still loading.
- [x] **Recover in place.** Keep loaded tiles and the current scroll position if pagination fails. For a timeout or transient network error, retry the same cursor once after a short delay. Pause requests while offline and resume the pending page once on reconnect. If the page still fails, show an inline **Retry** for that request. An individual thumbnail failure gets a tile placeholder and leaves the post link usable.
- [ ] **Measure before tuning.** Compare regular and throttled mobile runs using time to first visible thumbnail, time to fill the first screen, bytes transferred before scrolling, and waits at the end during scrolling. Use the results to tune batch sizes and how early the next request starts. Check thumbnail sizes separately if image bytes dominate.

### 1.4 Add owner deletion and refresh

- [x] Add a named request for `DELETE /api/v1/posts/{post_id}` using the existing API client, which already handles `204 No Content`. Keep the existing detail route and give users a way back to Profile when they arrive from the grid.
- [x] Show **Delete post** on detail only when the signed-in user owns an eligible post. Pass the owner's `profile.id` from the authenticated app and compare it with `post.author.id`. The API enforces ownership. Include failed uploads so owners can remove them.
- [x] Use a keyboard-accessible confirmation that identifies the post. Cancel leaves the post in place. While deleting, prevent duplicate submissions. On failure, keep the user on the post and show feedback with a way to retry. If the post is already gone, give the user a way back to Profile.
- [x] After success, return to Profile, reload the grid from the first page, and refresh the profile stats. Read the published count from the server so removing a failed upload leaves it unchanged. [Post detail](../frontend/src/pages/PostPage.jsx) · [Profile stats](../frontend/src/App.jsx)

### 1.5 Verify before moving to engagement

| Scenario | Expected result |
| --- | --- |
| Publish a photo with the real worker running | The new thumbnail appears in Profile, opens the correct detail, and increases the post count on Profile after publication. |
| Close the composer while the worker is paused, then resume the worker | Profile shows **Processing**. Checking status after publication replaces the status with a thumbnail and refreshes the count. |
| Remove a failed upload | The failed entry disappears and the published count stays the same. |
| Cancel deletion, then confirm it | Cancel leaves the post visible. Confirmation removes it from the grid, decrements the published count once, and makes the old link show that the post is unavailable. |
| Use a second signed-in account | The post list and detail expose published posts only. The API rejects deletion by the second account. |
| Scroll through several pages on mobile and desktop | The next batch starts automatically near the end. Rapid scrolling and resizing preserve loaded tiles and avoid duplicate requests and tiles. Requests stop at the final page. |
| Open Profile with throttled mobile data | The first screen's thumbnails get priority, later batches use the smaller buffer, and images appear without layout shifts. |
| Go offline during a later page load, then reconnect | Loaded items and scroll position stay in place. Pagination resumes at the same cursor, and a persistent failure exposes a retry. |
| Open Profile on mobile and desktop | The grid, detail, and confirmation are usable with touch and keyboard. An empty profile and a failed first request have distinct actions. |

- [x] Run `npm run build` from `frontend`, run the backend suite, and check the browser flow against the local API, PostgreSQL, MinIO, and worker. Reuse the existing coverage for cursor ordering, ownership, and counter updates. [Local setup](../README.md) · [Post tests](../tests/test_posts.py)

Browser verification used local PostgreSQL, MinIO, and the media worker. It covered publication, failed uploads, owner-only deletion, and 72 unique posts across cursor pages. On a 390 × 844 browser viewport, the normal connection loaded 21 posts and prefetched 42. The throttled run requested 18 thumbnails before scrolling, compared with 36 on the normal connection, and recovered after going offline and after a forced page failure.

## 2. Engagement and following

1. **Post actions.** Sketch the reusable post card and detail controls. Wire like and save to the existing endpoints, initialize from `post.viewer`, and update the relevant UI from the response. Prevent duplicate submissions and keep failed actions retryable.
2. **Comments and Saved.** Add the existing flat, paginated comment thread to detail, with posting and deletion governed by the API's permissions. Add an account-private Saved screen backed by `GET /api/v1/me/saved`. Removing a save should remove the card from that screen after success.
3. **Other users' profiles.** Define the profile response fields and route, then add a read endpoint for the signed-in viewer to see another user's profile. Reuse the post grid and connect follow, unfollow, and cursor-paginated follower and following lists. Keep the current editing controls on the owner's profile.
4. **Acceptance check.** One test account publishes a photo. A second opens the author's profile, follows them, and likes, comments on, and saves the post. Reload to verify those actions persist, then check that each account's Saved list reflects its own saves. [Social API](../app/social/router.py)

## 3. Phase 2 Home feed

1. **Set the feed contract.** Proposed first version includes published photos from accounts the viewer follows and the viewer's own published photos. Confirm inclusion rules and define the endpoint, response shape, and stable cursor ordering by `created_at DESC, id DESC` before implementation.
2. **Build and test the read path.** Start with a chronological database query using the existing follow graph and post serializer. Cover visibility, follow and unfollow, tied timestamps, deleted posts, and page boundaries.
3. **Connect Home.** Replace the placeholder with reusable post cards and paginated loading. Provide an empty-state action to create a post and add a path to find people once Search ships.
4. **Acceptance check.** Verify with multiple accounts, then measure latency and inspect the query plan with realistic seeded data, including an author with at least 10,000 followers. Compare the baseline with the PRD's local cached target before choosing caching or ranking work. [Latency target](prd.md#4-non-functional-requirements)

## 4. Phase 2 Search and Explore

1. **Username search.** Define prefix matching, result limits, and ordering. Ship the search screen with results linking to the profiles built in milestone 2. Verify matches, empty results, and request retries.
2. **Hashtag search.** Decide how to extract and normalize hashtags, where to store them, and how to keep search results consistent when posts are deleted. Ship prefix matching before extending username and hashtag queries with fuzzy matching.
3. **Explore.** Define a trending window and how recent likes and comments contribute to engagement velocity. Build a paginated endpoint for published posts, reuse the post cards, and link each result to detail. Verify that recent engagement affects ordering and that removed posts disappear from results. [Discovery requirements](prd.md)

The later roadmap phases cover notifications, live counters, Stories, and video. [Product roadmap](prd.md)
