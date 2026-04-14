<script lang="ts">
	import MapMarker from '~icons/mdi/map-marker';
	import Star from '~icons/mdi/star';
	import TrendingUp from '~icons/mdi/trending-up';
	import OpenInNew from '~icons/mdi/open-in-new';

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

	function trackClick() {
		fetch('/api/ml/track/click/', {
			method: 'POST',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({ location_id: location.id })
		}).catch(() => {});
	}

	function openMaps() {
		trackClick();
		if (location.latitude && location.longitude) {
			window.open(
				`https://www.google.com/maps/search/?api=1&query=${location.latitude},${location.longitude}`,
				'_blank',
				'noopener'
			);
		}
	}

	$: categoryLabel = Array.isArray(location.category)
		? location.category[0]
		: location.category ?? 'Place';

	$: popularityPct = Math.min(100, Math.round((location.location_popularity / 20) * 100));
</script>

<div
	class="card bg-base-100 shadow hover:shadow-md transition-all duration-200 border border-base-300 cursor-pointer group"
	on:click={openMaps}
	on:keypress={(e) => e.key === 'Enter' && openMaps()}
	role="button"
	tabindex="0"
	aria-label="Open {location.name ?? 'location'} in Google Maps"
>
	<div class="card-body p-4 space-y-2">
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