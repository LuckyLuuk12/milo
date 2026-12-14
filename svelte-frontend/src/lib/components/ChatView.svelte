<script lang="ts">
	import favicon from '#lib/assets/milo.png';
	import type { Profile } from '#lib';
	import type { ChatMessage, ChatButton } from '#lib';
	import { linkify } from '#lib/utils/linkify.ts';

	let {
		profile,
		messages,
		isReady,
		isSending,
		onResponseButton,
		formatTimestamp
	}: {
		profile: Profile;
		messages: ChatMessage[];
		isReady: boolean;
		isSending: boolean;
		onResponseButton: (button: ChatButton) => void;
		formatTimestamp: (value: string) => string;
	} = $props();

	let groupedMessages = $derived.by(() => {
		const groups: {
			sender: ChatMessage['sender'];
			intro: boolean;
			messages: ChatMessage[];
		}[] = [];

		for (const message of messages) {
			const lastGroup = groups[groups.length - 1];
			const intro = message.kind === 'intro';

			if (lastGroup && !intro && !lastGroup.intro && lastGroup.sender === message.sender) {
				lastGroup.messages.push(message);
			} else {
				groups.push({
					sender: message.sender,
					intro,
					messages: [message]
				});
			}
		}

		return groups;
	});

	// The intro buttons start a conversation, so they're only offered until
	// the user has said something. Later they would interrupt a running flow.
	let hasUserMessage = $derived(messages.some((message) => message.sender === 'user'));

	let messagesElement: HTMLDivElement;

	export function scrollToBottom() {
		if (messagesElement) {
			messagesElement.scrollTop = messagesElement.scrollHeight;
		}
	}

	/**
	 * When a selection spans more than one message, copy it as a transcript:
	 * one line per message, "> " for Milo and "< " for the user. A selection
	 * inside a single message is copied as plain text.
	 */
	function handleCopy(event: ClipboardEvent) {
		// A copy from a text field (like the message input) copies that
		// field's own selection. In Firefox, a selection across messages can
		// still be active at the same time.
		if (
			event.target instanceof HTMLInputElement ||
			event.target instanceof HTMLTextAreaElement ||
			(event.target instanceof HTMLElement && event.target.isContentEditable)
		) {
			return;
		}

		const selection = window.getSelection();

		if (
			!messagesElement ||
			!selection ||
			selection.isCollapsed ||
			!selection.rangeCount ||
			!event.clipboardData
		) {
			return;
		}

		const first = selection.getRangeAt(0);
		const last = selection.getRangeAt(selection.rangeCount - 1);

		const lines = Array.from(
			messagesElement.querySelectorAll<HTMLElement>('[data-copy-sender]')
		)
			.filter((element) => selection.containsNode(element, true))
			.map((element) => {
				// Only the selected part of the first and last message.
				const range = document.createRange();
				range.selectNodeContents(element);

				if (first.compareBoundaryPoints(Range.START_TO_START, range) > 0) {
					range.setStart(first.startContainer, first.startOffset);
				}

				if (last.compareBoundaryPoints(Range.END_TO_END, range) < 0) {
					range.setEnd(last.endContainer, last.endOffset);
				}

				const text = range.toString().trim();
				const prefix = element.dataset.copySender === 'user' ? '<' : '>';

				return text ? `${prefix} ${text}` : '';
			})
			.filter(Boolean);

		if (lines.length < 2) return;

		event.preventDefault();
		event.clipboardData.setData('text/plain', lines.join('\n'));
	}
</script>

<!-- Message text with URLs and phone numbers as links (no {@html}, so text can't inject markup). -->
{#snippet linkedText(text: string)}{#each linkify(text) as part, i (i)}{#if part.type === 'link'}<a
				class="message-link"
				href={part.href}
				target={part.external ? '_blank' : undefined}
				rel={part.external ? 'noopener noreferrer' : undefined}>{part.text}</a
			>{:else}{part.text}{/if}{/each}{/snippet}

<!-- On window: with Ctrl+A the copy event does not start inside the message list. -->
<svelte:window oncopy={handleCopy} />

<div class="messages" bind:this={messagesElement}>
	{#if !isReady}
		<div class="empty-state">
			<p>Initializing Milo...</p>
		</div>
	{:else if !messages.length}
		<div class="empty-state">
			<img src={favicon} alt="" />
			<h3>What can I help you with?</h3>
			<p>Send a message to get started.</p>
		</div>
	{:else}
		{#each groupedMessages as group, index (group.messages[0].id ?? index)}
			{#if group.intro}
				{@const intro = group.messages[0]}
				<section class="intro" aria-label="Milo's welcome">
					<img class="intro-avatar" src={favicon} alt="" />
					<p class="intro-text" data-copy-sender="bot">{@render linkedText(intro.message)}</p>

					{#if intro.buttons?.length && !hasUserMessage}
						<div class="intro-buttons">
							{#each intro.buttons as button, i (`${button.title ?? 'button'}-${i}`)}
								<button
									type="button"
									disabled={isSending}
									onclick={() => onResponseButton(button)}
								>
									{button.title ?? button.payload ?? 'Select'}
								</button>
							{/each}
						</div>
					{/if}

					{#if !hasUserMessage}
						<p class="intro-hint">or just type whatever's on your mind</p>
					{/if}
				</section>
			{:else}
			<article class="message" class:user-message={group.sender === 'user'}>
				{#if group.sender !== 'user'}
					<img class="avatar" src={favicon} alt="" />
				{/if}

				<div class="message-content">
					<div class="message-meta">
						<span>{group.sender === 'user' ? profile.username : 'Milo'}</span>
						<time>{formatTimestamp(group.messages[group.messages.length - 1].timestamp)}</time>
					</div>

					<div class="bubble" class:user-bubble={group.sender === 'user'}>
						{#each group.messages as message, messageIndex (message.id ?? messageIndex)}
							{#if messageIndex > 0}
								<div class="message-break"></div>
							{/if}

							{#if message.message}
								<div class="message-text" data-copy-sender={message.sender}>{@render linkedText(message.message)}</div>
							{/if}

							{#if message.image}
								<img
									class="message-image"
									src={message.image}
									alt="Sent by Milo"
									loading="lazy"
								/>
							{/if}

							{#if message.buttons?.length}
								<div class="response-buttons">
									{#each message.buttons as button, i (`${button.title ?? button.text ?? 'button'}-${i}`)}
										<button
											type="button"
											disabled={isSending}
											onclick={() => onResponseButton(button)}
										>
											{button.title ?? button.text ?? button.payload ?? 'Select'}
										</button>
									{/each}
								</div>
							{/if}
						{/each}
					</div>
				</div>

				{#if group.sender === 'user'}
					{#if profile.avatar}
						<img class="avatar" src={profile.avatar} alt="" />
					{:else}
						<span class="avatar placeholder">
							{profile.username.slice(0, 1).toUpperCase()}
						</span>
					{/if}
				{/if}
			</article>
			{/if}
		{/each}
	{/if}

	{#if isSending}
		<article class="message">
			<img class="avatar" src={favicon} alt="" />
			<div class="message-content">
				<div class="message-meta">Milo</div>
				<div class="bubble typing" role="status" aria-label="Milo is typing">
					<span></span><span></span><span></span>
				</div>
			</div>
		</article>
	{/if}
</div>

<style>
	.messages {
		display: flex;
		min-height: 0;
		flex: 1;
		flex-direction: column;
		gap: 14px;
		overflow-y: auto;
		padding: 16px clamp(48px, 3vw, 64px);
		scroll-behavior: smooth;
	}

	.message-break {
		height: 0.8em;
	}

	.empty-state {
		display: flex;
		flex: 1;
		flex-direction: column;
		align-items: center;
		justify-content: center;
		text-align: center;

		img {
			width: 42px;
			height: 42px;
			margin-bottom: 10px;
			object-fit: contain;
		}

		h3 {
			margin: 0;
			font-size: 16px;
			font-weight: 500;
		}

		p {
			margin: 7px 0 0;
			color: var(--text-secondary);
			font-size: 12px;
		}
	}

	.message {
		display: flex;
		align-items: flex-start;
    justify-content: flex-start;
		gap: 8px;

		&.user-message {
      flex-direction: row;
			justify-content: flex-end;
		}
	}

	.avatar {
		width: 34px;
		height: 34px;
		flex-shrink: 0;
		border-radius: 50%;
		object-fit: cover;
	}

	.placeholder {
		display: grid;
		place-items: center;
		background: var(--primary-light);
		color: var(--primary-color);
		font-size: 14px;
		font-weight: 600;
	}

	.message-content {
		display: grid;
		min-width: 0;
		max-width: min(82%, 720px);
		gap: 3px;
	}

	.user-message .message-content {
		justify-items: end;
	}

	.message-meta {
		display: flex;
		gap: 7px;
		color: var(--text-secondary);
		font-size: 10px;

		time {
			font-size: 10px;
		}
	}

	.bubble {
		width: fit-content;
		max-width: 100%;
		border-radius: 8px;
		background: var(--hover-color);
		font-size: 13px;
		line-height: 1.55;
		overflow-wrap: anywhere;
	}

	.user-bubble {
		background: var(--primary-light);
	}

	.message-text {
		white-space: pre-wrap;
	}

	.message-link {
		color: var(--primary-color);
		text-decoration: underline;
		text-underline-offset: 2px;
		overflow-wrap: anywhere;

		&:hover {
			text-decoration-thickness: 2px;
		}

		&:focus-visible {
			outline: 2px solid var(--primary-color);
			outline-offset: 1px;
			border-radius: 2px;
		}
	}

	.message-image {
		display: block;
		max-width: min(100%, 420px);
		max-height: 360px;
		margin-top: 6px;
		border-radius: 5px;
		object-fit: contain;
	}

	.response-buttons {
		display: flex;
		flex-wrap: wrap;
		gap: 5px;
		margin: 8px;

		button {
			padding: 5px 8px;
			border: 1px solid var(--border-color);
			border-radius: 5px;
			background: var(--input-bg);
			color: var(--primary-color);
			font: inherit;
			font-size: 11px;
			cursor: pointer;

			&:hover:not(:disabled) {
				border-color: var(--primary-color);
			}

			&:disabled {
				opacity: 0.45;
				cursor: default;
			}
		}
	}

	.typing {
		display: flex;
		align-items: center;
		gap: 4px;
		padding: 11px 13px;

		span {
			width: 7px;
			height: 7px;
			border-radius: 50%;
			background: var(--text-secondary);
			animation: typing-bounce 1.2s ease-in-out infinite;

			&:nth-child(2) {
				animation-delay: 0.15s;
			}

			&:nth-child(3) {
				animation-delay: 0.3s;
			}
		}
	}

	@keyframes typing-bounce {
		0%,
		60%,
		100% {
			opacity: 0.35;
			transform: translateY(0);
		}

		30% {
			opacity: 1;
			transform: translateY(-4px);
		}
	}

	@media (prefers-reduced-motion: reduce) {
		.typing span {
			animation: typing-fade 1.2s ease-in-out infinite;
		}
	}

	@keyframes typing-fade {
		0%,
		100% {
			opacity: 0.35;
		}

		50% {
			opacity: 1;
		}
	}

	.intro {
		display: flex;
		width: min(100%, 460px);
		flex-direction: column;
		align-items: center;
		margin: 24px auto 12px;
		text-align: center;
	}

	.intro-avatar {
		width: 64px;
		height: 64px;
		margin-bottom: 10px;
		object-fit: contain;
	}

	.intro-text {
		margin: 0 0 16px;
		font-size: 17px;
		font-weight: 500;
		line-height: 1.4;
	}

	.intro-buttons {
		display: grid;
		width: 100%;
		grid-template-columns: repeat(2, minmax(0, 1fr));
		gap: 8px;

		button {
			padding: 12px 10px;
			border: 1px solid var(--border-color);
			border-radius: 10px;
			background: var(--input-bg);
			color: var(--text-primary);
			font: inherit;
			font-size: 13px;
			cursor: pointer;
			transition:
				border-color 0.15s,
				background 0.15s,
				transform 0.15s;

			&:hover:not(:disabled) {
				border-color: var(--primary-color);
				background: var(--primary-light);
				transform: translateY(-1px);
			}

			&:focus-visible {
				outline: 2px solid var(--primary-color);
				outline-offset: 2px;
			}

			&:disabled {
				opacity: 0.45;
				cursor: default;
			}

			/* An odd last option (the chitchat one) spans the full width. */
			&:last-child:nth-child(odd) {
				grid-column: 1 / -1;
				padding: 14px 10px;
				border-color: var(--primary-color);
				color: var(--primary-color);
				font-weight: 500;
			}
		}
	}

	.intro-hint {
		margin: 12px 0 0;
		color: var(--text-secondary);
		font-size: 11px;
	}

	@media (max-width: 700px) {
		.messages {
			padding: 10px;
		}

		.message-content {
			max-width: 88%;
		}
	}
</style>