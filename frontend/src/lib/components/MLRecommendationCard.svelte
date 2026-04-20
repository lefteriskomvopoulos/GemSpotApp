<script lang="ts">
	import MapMarker from '~icons/mdi/map-marker';
	import Star from '~icons/mdi/star';
	import StarOutline from '~icons/mdi/star-outline';
	import TrendingUp from '~icons/mdi/trending-up';
	import OpenInNew from '~icons/mdi/open-in-new';
	import CommentOutline from '~icons/mdi/comment-outline';
	import Send from '~icons/mdi/send';
	import { onMount } from 'svelte';

	export let location: {
		id: string;
		name: string | null;
		latitude: number | null;
		longitude: number | null;
		category: string | null;
		price: string | null;
		avg_rating: number;
		location_popularity: number;
	};
	export let modelVersion: string = 'unknown';

	let userRating = 0;
	let hoverRating = 0;
	let ratingSubmitted = false;
	let ratingError = false;

	// Read persisted rating on the client only (localStorage is not available during SSR)
	onMount(() => {
		const raw = localStorage.getItem(`gemspot_rated_${location.id}`);
		if (raw) {
			userRating = parseInt(raw, 10);
			ratingSubmitted = true;
		}
	});

	// Comment state
	let showComment = false;
	let commentText = '';
	let commentSubmitting = false;
	let commentSubmitted = false;
	let commentError = false;

	async function openMaps() {
		if (location.latitude && location.longitude) {
			// Fire click event (best-effort — don't await)
			fetch('/api/gemspot/click/', {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ gmap_id: location.id, model_version: modelVersion })
			}).catch(() => {});

			window.open(
				`https://www.google.com/maps/search/?api=1&query=${location.latitude},${location.longitude}`,
				'_blank',
				'noopener'
			);
		}
	}

	async function submitRating(stars: number) {
		if (ratingSubmitted) return;
		userRating = stars;
		ratingError = false;
		try {
			const res = await fetch('/api/gemspot/rate/', {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ gmap_id: location.id, rating: stars, model_version: modelVersion })
			});
			if (res.ok) {
				ratingSubmitted = true;
				localStorage.setItem(`gemspot_rated_${location.id}`, String(stars));
			} else {
				ratingError = true;
				userRating = 0;
			}
		} catch {
			ratingError = true;
			userRating = 0;
		}
	}

	async function submitComment() {
		const text = commentText.trim();
		if (!text || commentSubmitting) return;
		commentSubmitting = true;
		commentError = false;
		try {
			const res = await fetch('/api/gemspot/comment/', {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ gmap_id: location.id, text, model_version: modelVersion })
			});
			if (res.ok) {
				commentSubmitted = true;
				commentText = '';
				showComment = false;
			} else {
				commentError = true;
			}
		} catch {
			commentError = true;
		} finally {
			commentSubmitting = false;
		}
	}

	$: categoryLabel = Array.isArray(location.category)
		? location.category[0]
		: location.category ?? 'Place';

	$: displayRating = hoverRating || userRating;
</script>

<div class="card bg-base-100 shadow hover:shadow-md transition-all duration-200 border border-base-300">
	<!-- Clickable area: opens Google Maps + fires click event -->
	<div
		class="card-body p-4 space-y-2 cursor-pointer group"
		on:click={openMaps}
		on:keypress={(e) => e.key === 'Enter' && openMaps()}
		role="button"
		tabindex="0"
		aria-label="Open {location.name ?? 'location'} in Google Maps"
	>
		<!-- Name + open icon -->
		<div class="flex items-start justify-between gap-2">
			<span class="font-semibold text-base line-clamp-2 group-hover:text-primary transition-colors">
				{location.name ?? 'Unknown place'}
			</span>
			<OpenInNew class="w-4 h-4 text-base-content/40 flex-shrink-0 mt-0.5" />
		</div>

		<!-- Category badge -->
		{#if categoryLabel}
			<span class="badge badge-ghost badge-sm truncate max-w-full">{categoryLabel}</span>
		{/if}

		<!-- Stats row -->
		<div class="flex flex-wrap items-center gap-3 text-sm text-base-content/70">
			{#if location.avg_rating > 0}
				<div class="flex items-center gap-1">
					<Star class="w-4 h-4 text-warning" />
					<span>{location.avg_rating.toFixed(1)}</span>
				</div>
			{/if}

			{#if location.location_popularity > 0}
				<div class="flex items-center gap-1">
					<TrendingUp class="w-4 h-4 text-success" />
					<span>{location.location_popularity.toFixed(0)}</span>
				</div>
			{/if}

			{#if location.price}
				<span class="badge badge-ghost badge-sm">{location.price}</span>
			{/if}

			{#if location.latitude && location.longitude}
				<div class="flex items-center gap-1 ml-auto">
					<MapMarker class="w-3.5 h-3.5 text-primary" />
					<span class="text-xs">{location.latitude.toFixed(2)}, {location.longitude.toFixed(2)}</span>
				</div>
			{/if}
		</div>
	</div>

	<!-- Rating + comment row -->
	<div class="px-4 pb-3 pt-1 border-t border-base-200 flex items-center gap-2">
		<!-- Stars -->
		{#if ratingSubmitted}
			<span class="text-xs text-success font-medium">Rated {userRating}/5</span>
		{:else}
			<span class="text-xs text-base-content/50 mr-1">Rate:</span>
			{#each [1, 2, 3, 4, 5] as star}
				<button
					class="p-0.5 rounded transition-colors focus:outline-none"
					on:click|stopPropagation={() => submitRating(star)}
					on:mouseenter={() => (hoverRating = star)}
					on:mouseleave={() => (hoverRating = 0)}
					aria-label="Rate {star} star{star !== 1 ? 's' : ''}"
				>
					{#if star <= displayRating}
						<Star class="w-4 h-4 text-warning" />
					{:else}
						<StarOutline class="w-4 h-4 text-base-content/30 hover:text-warning" />
					{/if}
				</button>
			{/each}
			{#if ratingError}
				<span class="text-xs text-error ml-1">Failed</span>
			{/if}
		{/if}

		<!-- Comment toggle -->
		<button
			class="ml-auto p-1 rounded transition-colors focus:outline-none {commentSubmitted ? 'text-success' : 'text-base-content/40'}"
			on:click|stopPropagation={() => { showComment = !showComment; }}
			title={commentSubmitted ? 'Comment sent' : 'Leave a comment'}
		>
			<CommentOutline class="w-4 h-4" />
		</button>
	</div>

	<!-- Comment input (toggled) -->
	{#if showComment}
		<div class="px-4 pb-3 flex gap-2 border-t border-base-200 pt-2">
			<input
				class="input input-bordered input-sm flex-1 text-sm"
				placeholder="What did you think?"
				maxlength="1000"
				bind:value={commentText}
				on:keydown={(e) => e.key === 'Enter' && submitComment()}
			/>
			<button
				class="btn btn-sm btn-primary"
				class:loading={commentSubmitting}
				disabled={commentSubmitting || !commentText.trim()}
				on:click|stopPropagation={submitComment}
				aria-label="Submit comment"
			>
				<Send class="w-4 h-4" />
			</button>
			{#if commentError}
				<span class="text-xs text-error self-center">Failed</span>
			{/if}
		</div>
	{/if}
</div>

<style>
	.line-clamp-2 {
		display: -webkit-box;
		-webkit-line-clamp: 2;
		line-clamp: 2;
		-webkit-box-orient: vertical;
		overflow: hidden;
	}
</style>
