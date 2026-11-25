# PixelBase next-phase plan

PixelBase can publish a single photo through the upload worker, open the published post, and show the published post count on Home and Profile. The next milestone is to make posts easy to find and interact with, then build the feed and discovery features in the [product roadmap](prd.md).

## 1. Profile posts and post management

- [ ] Prepare desktop and mobile mockups for the profile post grid and post detail. Review them before building the UI.
- [ ] Load the signed-in user's photos with `GET /api/v1/users/{username}/posts`. Use thumbnails in the grid, open the existing detail route on selection, and support cursor pagination.
- [ ] Show loading, empty, and error states. Keep processing and failed posts visible only to the owner where appropriate, with a clear status and a way to remove failed posts.
- [ ] Add owner-only post deletion with confirmation. After a successful deletion, refresh the grid and published post count.
- [ ] Verify that a newly published photo appears in the owner's grid and that deleting it updates both the grid and the count.

## 2. Engagement and following

- [ ] Design post cards, comments, Saved, and another user's profile. Reuse the post card across Home, Saved, and Explore as those screens ship.
- [ ] Connect like, unlike, save, and unsave to the existing API. Initialize controls from the post's viewer state and show a retryable error if an action fails.
- [ ] Add paginated comments with posting and deletion under the existing permissions. Add a private Saved screen using `GET /api/v1/me/saved`.
- [ ] Define the public profile response the frontend needs. Add a read endpoint if required, then connect follow, unfollow, and paginated follower and following lists.
- [ ] Verify with two accounts. One publishes a photo and the other finds it, follows the author, likes, comments, and saves. Check that saved posts remain private.

## 3. Phase 2 Home feed

- [ ] Specify which accounts appear in Home, including whether it includes the viewer's own posts.
- [ ] Design and implement a chronological feed API for published photos with stable cursor pagination. Test ordering, pagination, and post visibility.
- [ ] Replace the Home placeholder with the feed. Include loading, empty, and error states and a way to find people when the feed is empty.
- [ ] Measure feed latency with realistic data and an account with at least 10,000 followers. Use the results to guide ranking and caching work.

## 4. Phase 2 Search and Explore

- [ ] Start with username prefix search and link results to public profiles.
- [ ] Decide how hashtags are extracted, stored, and searched. Add hashtag search and fuzzy matching after the prefix search works.
- [ ] Define the time window and engagement signals for trending posts, then build Explore and connect cards to post detail.

Keep notifications, live counters, Stories, and video in their later roadmap phases. Start with the profile grid and post detail mockups so the next frontend change can be reviewed as one complete flow.
