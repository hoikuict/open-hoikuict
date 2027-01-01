"""Image classification shared by timeline upload, rendering and delivery."""

INLINE_IMAGE_TYPES = frozenset({
    'image/jpeg', 'image/png', 'image/gif', 'image/webp', 'image/avif',
    'image/bmp', 'image/x-icon', 'image/vnd.microsoft.icon',
})


def inline_image_type(content_type: str | None) -> str | None:
    """Return only a browser image MIME; never infer one from a filename."""
    media_type = (content_type or '').partition(';')[0].strip().lower()
    return media_type if media_type in INLINE_IMAGE_TYPES else None


def is_staff_image(attachment) -> bool:
    # Older kiosk uploads marked even JPEG/PNG as non-images. Recover their
    # display from the stored MIME without rewriting posts or attachment rows.
    # Keep the staff portal's existing treatment of image-flagged attachments.
    return bool(attachment.is_image or inline_image_type(attachment.content_type))
